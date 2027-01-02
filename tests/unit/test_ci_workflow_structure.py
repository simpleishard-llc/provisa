# Copyright (c) 2026 Kenneth Stott
# Canary: 318949f1-7d73-4478-a8d0-ee2fb2560c5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The workflows share their setup through composite actions, and none carries a copy.

Every false red of the v0.1.0-alpha.477 round was one lane's setup having drifted from
another's: the amd64 job had no Trino plugin cache (Maven Central 404, no test ran), the core UI
lane had neither data-quality checker nor the SQL Server ODBC driver, and two of the four macOS
installer jobs carried a shorter copy of the signing import. Each kind of setup now lives in one
action under .github/actions and every job that needs it calls that action. These guards hold
the shape, with no list of exceptions beyond the one stated below (the NixOS guest)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import fnmatch
import tempfile
import tomllib
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO / ".github" / "workflows").glob("*.yml"))
ACTIONS = sorted((REPO / ".github" / "actions").glob("*/action.yml"))

# A command that runs inside the NixOS guest (packaging/nixos/vm-run '...'), not on the runner.
# A composite action runs on the runner: it cannot install into the guest, which has no access
# to the runner's tool cache, its node_modules or its apt. The guest's installs are the one
# setup the actions cannot carry.
_IN_THE_GUEST = "packaging/nixos/vm-run"

# Setup that belongs to an action, and the action that owns it.
_OWNED = {
    r"astral-sh/setup-uv": "setup-python",
    r"\buv sync\b": "setup-python",
    r"\bnpm ci\b": "setup-ui",
    r"playwright install": "setup-ui",
    r"msodbcsql18": "mssql-odbc",
    r"pip install[^\n]*mkdocs": "docs-site-deps",
    r"security import\b": "apple-signing",
    r"key: (\$\{\{ inputs.key-prefix \}\})?trino-plugins-": "trino-plugins",
    r"KEY: (\$\{\{ inputs.key-prefix \}\})?provisa-functions-": "trino-plugins",
    r"key: pyodide-downloads-": "pyodide-downloads",
    r"duckdb-ext-wheels-\$\{\{ steps\.label": "duckdb-ext-wheels",
    r"gh release create": "ensure-release",
    r"rm -rf /usr/share/dotnet": "free-runner-disk",
}


def _jobs():
    for path in WORKFLOWS:
        for job, body in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            yield path.name, job, body


def _steps():
    for workflow, job, body in _jobs():
        for step in body.get("steps") or []:
            yield f"{workflow}:{job}:{step.get('name') or step.get('uses')}", step


def test_every_local_action_or_workflow_a_job_uses_exists():
    used = []
    for where, step in _steps():
        if (step.get("uses") or "").startswith("./"):
            used.append((where, step["uses"]))
    for workflow, job, body in _jobs():
        if (body.get("uses") or "").startswith("./"):
            used.append((f"{workflow}:{job}", body["uses"]))
    assert used, "no local action is used at all"
    for where, target in used:
        path = REPO / target
        found = (
            path.is_file()
            if target.endswith((".yml", ".yaml"))
            else (path / "action.yml").is_file()
        )
        assert found, f"{where} uses {target}, which does not exist"


def test_no_workflow_step_carries_setup_an_action_owns():
    """On the runner, each kind of setup is installed by its action and nowhere else."""
    inline = []
    for where, step in _steps():
        text = f"{step.get('uses') or ''}\n{step.get('run') or ''}"
        if _IN_THE_GUEST in text:
            continue
        for pattern, action in _OWNED.items():
            if re.search(pattern, text):
                inline.append(f"{where}: `{pattern}` belongs to .github/actions/{action}")
    assert inline == []


def test_each_owned_setup_is_in_exactly_its_own_action():
    for pattern, action in _OWNED.items():
        holders = [p.parent.name for p in ACTIONS if re.search(pattern, p.read_text())]
        assert holders == [action], f"`{pattern}` is in {holders}, expected only {action}"


def _locked_uv_version() -> str:
    lock = (REPO / "uv.lock").read_text()
    match = re.search(r'^\[\[package\]\]\nname = "uv"\nversion = "([^"]+)"', lock, re.M)
    assert match, "uv.lock locks no uv package"
    return match.group(1)


def _setup_uv_steps() -> list[tuple[str, dict]]:
    found = []
    for path in [*WORKFLOWS, *ACTIONS]:
        body = yaml.safe_load(path.read_text())
        if "runs" in body:
            step_lists = [body["runs"].get("steps") or []]
        else:
            step_lists = [job.get("steps") or [] for job in (body.get("jobs") or {}).values()]
        for steps in step_lists:
            for step in steps:
                if (step.get("uses") or "").startswith("astral-sh/setup-uv@"):
                    found.append((path.name if "runs" not in body else path.parent.name, step))
    return found


def test_every_uv_install_pins_the_exact_locked_version():
    """setup-uv given a range (or none, which reads pyproject's `uv>=0.11`) lists every uv release
    through the GitHub API at run time; that lookup failed in conformance-functions run
    45698279072 and the mariadb leg ran no test. An exact version makes no API call, and it is
    the version uv.lock locks, so the CI's uv and the runtime dependency are one version."""
    locked = _locked_uv_version()
    steps = _setup_uv_steps()
    assert steps, "no astral-sh/setup-uv step found"
    for where, step in steps:
        version = str((step.get("with") or {}).get("version", ""))
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), (
            f"{where}: {step.get('name')} installs uv without an exact version ({version!r})"
        )
        assert version == locked, f"{where}: {step.get('name')} pins uv {version}, uv.lock {locked}"


def test_a_failed_uv_install_is_named():
    """setup-uv's own failure printed no error in run 45698279072; the action names it."""
    steps = yaml.safe_load((REPO / ".github/actions/setup-python/action.yml").read_text())
    steps = steps["runs"]["steps"]
    uv_ids = [s["id"] for s in steps if (s.get("uses") or "").startswith("astral-sh/setup-uv@")]
    assert len(uv_ids) == len(
        [s for s in steps if (s.get("uses") or "").startswith("astral-sh/setup-uv@")]
    ), "every setup-uv step has an id"
    namers = [s for s in steps if "::error" in (s.get("run") or "") and "uv" in s["run"]]
    assert len(namers) == 1, "one step names a failed uv install"
    condition = namers[0]["if"]
    assert condition.startswith("failure()")
    for uv_id in uv_ids:
        assert f"steps.{uv_id}.outcome == 'failure'" in condition
    assert _locked_uv_version() in namers[0]["run"]
    assert "exit 1" in namers[0]["run"]


@pytest.mark.parametrize("action", ACTIONS, ids=lambda p: p.parent.name)
def test_a_composite_action_names_its_shell_and_hides_no_failing_command(action):
    """A composite step has no default shell, and `bash` there is not `bash -eo pipefail`: a step
    that pipes one command into another says `set -o pipefail` itself (the rule the workflows'
    own pipe guard holds for their steps)."""
    body = yaml.safe_load(action.read_text())
    assert body["runs"]["using"] == "composite"
    for step in body["runs"]["steps"]:
        if "run" not in step:
            continue
        assert step.get("shell") == "bash", (
            f"{action.parent.name}: {step.get('name')} names no shell"
        )
        script = re.sub(r"<<'EOF'.*?^\s*EOF$", "", step["run"], flags=re.S | re.M)
        script = re.sub(r"\\\n\s*", " ", script)
        piped = any(re.search(r"[^|]\|[^|]", line.split("#")[0]) for line in script.splitlines())
        if piped:
            assert re.search(r"set -[a-z]*o pipefail", script), (
                f"{action.parent.name}: {step.get('name')} pipes without pipefail"
            )


def test_an_action_reads_no_secret_itself():
    """A composite action cannot read secrets; what it needs is an input the caller passes."""
    for action in ACTIONS:
        assert not re.search(r"\bsecrets\.[A-Za-z_]", action.read_text()), action.parent.name


def test_every_job_that_needs_a_python_environment_gets_it_from_the_action():
    """A job that runs `uv run`/`uv pip`/`uv build` on the runner has called setup-python."""
    for workflow, job, body in _jobs():
        steps = body.get("steps") or []
        uses_uv = any(
            re.search(r"\buv (run|pip|build|export|tool)\b|\buvx\b", s.get("run") or "")
            and _IN_THE_GUEST not in (s.get("run") or "")
            for s in steps
        )
        if uses_uv:
            assert any((s.get("uses") or "") == "./.github/actions/setup-python" for s in steps), (
                f"{workflow}:{job} runs uv without the setup-python action"
            )


def test_the_python_sdk_job_tests_in_the_project_environment():
    """REQ-1984: the SDK's tests read each decorator through Provisa's own reader and manifest,
    which import the project's dependencies; with pytest and pyright alone,
    provisa.core.package_registries could not import sqlalchemy (run 45024448489)."""
    path = REPO / ".github" / "workflows" / "release-packages.yml"
    steps = yaml.safe_load(path.read_text())["jobs"]["build-sdk-python"]["steps"]
    uses = [s.get("uses") or "" for s in steps]
    assert "./.github/actions/setup-python" in uses
    assert not any(u.startswith("actions/setup-python") for u in uses)
    (test,) = [s for s in steps if "provisa-sdk/python/tests" in (s.get("run") or "")]
    assert test["run"].strip().startswith("uv run --frozen "), test["run"]
    assert uses.index("./.github/actions/setup-python") < steps.index(test)
    assert not any("pip install" in (s.get("run") or "") for s in steps)


def test_every_prebuilt_job_that_builds_the_app_image_frees_runner_disk_first():
    """The arm64 build of provisa/provisa:local (QEMU, the full site-packages copied between
    stages) next to the saved core and Trino images needs more disk than a hosted runner always
    leaves free: on an AWS-backed ubuntu-latest runner (run 41836852453) it ran out at the
    installer-to-runtime COPY, where Azure-backed runners had passed with the same inputs."""
    path = REPO / ".github" / "workflows" / "release-prebuilt.yml"
    builders = []
    for job, body in (yaml.safe_load(path.read_text())["jobs"] or {}).items():
        steps = body.get("steps") or []
        builds = [
            i for i, s in enumerate(steps) if "-t provisa/provisa:local" in (s.get("run") or "")
        ]
        if not builds:
            continue
        builders.append(job)
        frees = [
            i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/free-runner-disk"
        ]
        assert frees and frees[0] < builds[0], f"{job} builds the app image without freeing disk"
    assert set(builders) == {"pull-images-core", "pull-images-core-amd64"}, builders


def test_a_release_app_image_stages_the_duckdb_extension_wheels_its_own_run_built():
    """Run 45030695628: a release dry run publishes nothing, so the Pages index had no
    provisa-duckdb-ext wheels and the app image's stage step refused at Dockerfile
    `RUN python -m provisa.runtime_deps.stage_assets`. A real release builds its images before
    publish writes the Pages index, so it is no different. Both build the wheels in their own run
    and every app image build takes them as a build context. Neither source holding a wheel still
    stops the build."""
    for name in ("Dockerfile", "Dockerfile.dev"):
        dockerfile = (REPO / name).read_text()
        assert dockerfile.count("\nFROM scratch AS duckdb-ext-wheels\n") == 1, name
        stage = (
            "RUN --mount=type=bind,from=duckdb-ext-wheels,target=/duckdb-ext-wheels \\\n"
            "    --mount=type=bind,from=pgwire-bundles,target=/pgwire-bundles \\\n"
            "    PIP_FIND_LINKS=/duckdb-ext-wheels PROVISA_PGWIRE_BUNDLE_SEED=/pgwire-bundles \\\n"
            "    python -m provisa.runtime_deps.stage_assets\n"
        )
        assert stage in dockerfile, name
        assert dockerfile.count("provisa.runtime_deps.stage_assets") == 1, name

    extensions = yaml.safe_load(
        (REPO / ".github" / "workflows" / "build-duckdb-extensions.yml").read_text()
    )
    called = extensions[True]["workflow_call"]["inputs"]["publish"]
    assert called == {**called, "type": "boolean", "required": True}
    # Called from a release on its tag, it must not cancel the run "Release: cut" dispatches there.
    assert "${{ github.workflow }}" in extensions["concurrency"]["group"]
    uploads = [
        s["with"]["name"]
        for s in extensions["jobs"]["wheel"]["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact")
    ]
    # REQ-1989 (amended 2026-12-08): the wheels, and their recorded SHA-256 beside them; and the
    # reports, which a release publishing its dry run attaches from it.
    assert uploads == [
        "provisa-duckdb-ext-sbom",
        "provisa-duckdb-ext-wheels-sha256",
        "provisa-duckdb-ext-wheels",
    ]

    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "release-prebuilt.yml").read_text())[
        "jobs"
    ]
    leg = jobs["duckdb-extensions"]
    assert leg["uses"] == "./.github/workflows/build-duckdb-extensions.yml"
    # Attaches only on a release that builds on its tag; one publishing its dry run attaches that
    # run's files (attach-from-run, attach-extensions), and no extension build runs on the tag.
    assert leg["with"] == {"publish": "${{ inputs.publish }}"}
    for job in ("pull-images-core", "pull-images-core-amd64"):
        body = jobs[job]
        assert "duckdb-extensions" in body["needs"], job
        steps = body["steps"]
        names = [s.get("name") for s in steps]
        # A release's image as a dry run's: built before publish writes the Pages index.
        download = steps[names.index("DuckDB extension wheels")]
        assert "if" not in download, job
        assert download["uses"].startswith("actions/download-artifact@"), job
        assert download["with"] == {
            "name": "provisa-duckdb-ext-wheels",
            "path": "${{ runner.temp }}/duckdb-ext-wheels",
        }, job
        build = next(s for s in steps if "-t provisa/provisa:local" in (s.get("run") or ""))
        assert steps.index(download) < steps.index(build), job
        assert build["env"]["DUCKDB_EXT_WHEELS"] == download["with"]["path"], job
        assert '--build-context duckdb-ext-wheels="$DUCKDB_EXT_WHEELS"' in build["run"], job


_DUCKDB_EXT_ACTION = "./.github/actions/duckdb-ext-wheels"


def _workflow_jobs(name: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / name).read_text())["jobs"]


def _action_step(steps: list[dict], phase: str) -> int:
    [index] = [
        i
        for i, s in enumerate(steps)
        if s.get("uses") == _DUCKDB_EXT_ACTION and (s.get("with") or {}).get("phase") == phase
    ]
    return index


def test_every_ci_image_build_is_given_this_commits_duckdb_extension_wheels():
    """REQ-294: an image of a commit no release published finds no provisa-duckdb-ext wheels on
    the Pages index, and its stage step stops. Every CI build of Dockerfile or Dockerfile.dev is
    given the wheels the duckdb-ext-wheels action built from this commit, before it builds."""
    # The dev image, built by the tests the integration lanes and the cluster lane run.
    for path in (
        "tests/e2e/test_helm_minikube.py",
        "tests/integration/test_master_key_survives_recreate_compose.py",
    ):
        text = (REPO / path).read_text()
        assert "Dockerfile.dev" in text, path
        assert "*duckdb_ext_wheels.build_context_args()," in text, path
    from tests import duckdb_ext_wheels

    assert duckdb_ext_wheels.STAGE == "duckdb-ext-wheels"
    lanes = _workflow_jobs("integration-suite-lanes.yml")
    _action_step(lanes["trino-plugins"]["steps"], "prime")
    cluster = lanes["cluster"]
    assert "trino-plugins" in cluster["needs"]
    names = [s.get("name") for s in cluster["steps"]]
    assert _action_step(cluster["steps"], "restore") < names.index("Run lane")
    suite = lanes["suite"]
    assert "trino-plugins" in suite["needs"]
    assert suite["with"]["duckdb-ext-wheels"] is True
    lane = yaml.safe_load((REPO / LANE.removeprefix("./")).read_text())
    assert lane[True]["workflow_call"]["inputs"]["duckdb-ext-wheels"]["default"] is False
    steps = lane["jobs"]["lane"]["steps"]
    restore = _action_step(steps, "restore")
    assert steps[restore]["if"] == "inputs.duckdb-ext-wheels"
    assert restore < [s.get("name") for s in steps].index("Run lane")

    # The app image: docker-image.yml's build, and the AppImage's (release and NixOS).
    image = _workflow_jobs("docker-image.yml")["image"]["steps"]
    # The demo image's build (docker/demo.Dockerfile, REQ-2006) is FROM this one and stages none.
    [build] = [
        i
        for i, s in enumerate(image)
        if "docker build" in (s.get("run") or "") and "demo.Dockerfile" not in s["run"]
    ]
    assert _action_step(image, "prime") < build
    assert '--build-context duckdb-ext-wheels="$PROVISA_DUCKDB_EXT_WHEELS"' in image[build]["run"]
    for workflow, job in (("release-linux.yml", "build-linux"), ("nixos.yml", "appimage-build")):
        steps = _workflow_jobs(workflow)[job]["steps"]
        [build] = [i for i, s in enumerate(steps) if "build-appimage.sh" in (s.get("run") or "")]
        assert _action_step(steps, "prime") < build, workflow
    appimage = (REPO / "packaging/linux/build-appimage.sh").read_text()
    assert (
        'duckdb_ext=(--build-context "duckdb-ext-wheels=${PROVISA_DUCKDB_EXT_WHEELS}")' in appimage
    )
    assert '${duckdb_ext[@]+"${duckdb_ext[@]}"} \\\n' in appimage


def test_every_appimage_build_fetch_is_bounded_and_names_what_failed():
    """Release 513's packaging dry run (45843520492) died on a bare `curl` of appimagetool that
    stalled 134 s connecting to github.com and exited 28 with no retry. Every download in the
    AppImage build goes through curl_retry: a connect timeout, a total timeout, a fixed number of
    attempts, and a failure that names the asset and its URL."""
    appimage = (REPO / "packaging/linux/build-appimage.sh").read_text()
    body = appimage[appimage.index("curl_retry() {") :]
    body = body[: body.index("\n}\n")]
    assert "--connect-timeout" in body and "--max-time" in body
    assert re.search(r"for attempt in 1 2 3 4 5; do", body)
    assert 'err "Failed to download ${asset} from ${url} after 5 attempts"' in body
    # Outside curl_retry no line runs curl: each fetch is a call to it.
    rest = appimage.replace(body, "")
    bare = [line for line in rest.splitlines() if re.search(r"\bcurl -", line)]
    assert bare == [], bare
    assert 'curl_retry "appimagetool" "$APPIMAGETOOL_URL" "$APPIMAGETOOL"' in appimage


def test_the_duckdb_ext_wheels_action_builds_only_on_a_priming_miss():
    """The prime phase mirrors and builds only when the cache misses; the restore phase never
    builds, and takes the run's artifact on a miss. Both name the directory for the image build."""
    action = yaml.safe_load((REPO / ".github/actions/duckdb-ext-wheels/action.yml").read_text())
    steps = {s["name"]: s for s in action["runs"]["steps"]}
    miss = "steps.cache.outputs.cache-hit != 'true'"
    build = steps["Mirror the DuckDB extensions and build the wheels"]
    assert build["if"] == f"inputs.phase == 'prime' && {miss}"
    assert "scripts/ci/mirror_duckdb_extensions.py" in build["run"]
    assert "scripts/ci/build_duckdb_ext_wheels.sh" in build["run"]
    assert steps["Cache the duckdb-ext wheels"]["if"] == (
        f"github.ref_type != 'tag' && inputs.phase == 'prime' && {miss}"
    )
    download = steps["Download the run's duckdb-ext wheels"]
    assert download["if"] == f"inputs.phase == 'restore' && {miss}"
    upload = steps["Upload the run's duckdb-ext wheels"]
    assert upload["if"] == "inputs.phase == 'prime'"
    assert download["with"]["name"] == upload["with"]["name"] == "duckdb-ext-wheels"
    assert upload["with"]["if-no-files-found"] == "error"
    restore = steps["Restore the duckdb-ext wheels"]["with"]
    assert restore["key"] == steps["Cache the duckdb-ext wheels"]["with"]["key"]
    assert "PROVISA_DUCKDB_EXT_WHEELS=" in steps["duckdb-ext wheels directory"]["run"]
    # The key covers what decides the wheels' content.
    key = steps["duckdb-ext wheels key"]["env"]["KEY"]
    for source in (
        "packaging/duckdb-ext/**",
        "scripts/ci/mirror_duckdb_extensions.py",
        "scripts/ci/build_duckdb_ext_wheels.sh",
        "provisa/federation/duckdb_extensions.py",
    ):
        assert f"'{source}'" in key, source


# --- one lane workflow (stage 2) ------------------------------------------------------------------

LANE = "./.github/workflows/lane.yml"
_RUNNER = "playwright " + "test"
_LEAF_CHECK = "ci-leaf-check.yml"

# The suite's jobs that keep steps of their own (lane.yml's header says why): each carries live
# credentials or cluster tooling, and the lane workflow declares only the few secrets its callers
# pass by name instead of inheriting every one.
_OWN_STEPS = {
    "integration-suite-lanes.yml": {
        "cluster",
        "warehouse",
        "salesforce",
        "athena",
        "servicenow",
        "microsoft_365",
        "google_workspace",
    },
    # REQ-2012: carries the paid model keys of its own, as the live-account jobs do.
    "polly-bakeoff.yml": {"bakeoff"},
    # REQ-2006: walks the bundle it built before publishing it, with the build's live keys.
    "demo-bundles.yml": {"bundle"},
}


def _runs_a_lane(command: str) -> bool:
    container_suite = ("pytest" in command or "run_lane.py" in command) and any(
        d in command for d in ("tests/integration", "tests/steps", "tests/e2e", "run_lane.py")
    )
    return (container_suite and "--matrix" not in command) or _RUNNER in command


def _lane_callers():
    return [(w, j, b) for w, j, b in _jobs() if b.get("uses") == LANE]


def test_every_job_that_runs_the_container_suite_or_playwright_is_the_lane_workflow():
    callers = {f"{w}:{j}" for w, j, _b in _lane_callers() if w != _LEAF_CHECK}
    assert callers == {
        "amd64-engines.yml:exasol",
        "integration-suite-lanes.yml:suite",
        # Maintainer 2026-10-29: the UI specs on live cloud warehouses run only here, nightly.
        "integration-suite-lanes.yml:warehouse-ui",
        "ui-e2e-core.yml:playwright",
        "ui-e2e-core.yml:provisioning",
        "ui-e2e-swap-amd64.yml:playwright",
        "ui-e2e-trino.yml:playwright",
    }
    for workflow, job, body in _jobs():
        if workflow == "lane.yml" or job in _OWN_STEPS.get(workflow, ()):
            continue
        for step in body.get("steps") or []:
            command = step.get("run") or ""
            if _IN_THE_GUEST in command:
                continue
            assert not _runs_a_lane(command), (
                f"{workflow}:{job} runs a lane with steps of its own: {step.get('name')}"
            )


def test_a_lane_caller_names_a_command_and_scripts_that_exist():
    for workflow, job, body in _lane_callers():
        given = body["with"]
        # The lane workflow's own self-test calls it with a command that only writes a file.
        assert workflow == _LEAF_CHECK or _runs_a_lane(str(given["run"])), (
            f"{workflow}:{job} runs no lane"
        )
        for hook in ("prepare", "on-failure", "after"):
            if hook in given:
                named = [w for w in str(given[hook]).split() if w.endswith((".sh", ".py"))][0]
                script = (REPO / named.removeprefix("../")).resolve()
                assert script.is_file(), f"{workflow}:{job} {hook}: {script} does not exist"
                assert script.parent == REPO / "scripts" / "ci" / "lanes"


@pytest.mark.parametrize(
    "script", sorted((REPO / "scripts" / "ci" / "lanes").glob("*.sh")), ids=lambda p: p.name
)
def test_a_lane_script_fails_loud(script):
    """Its first command is `set -euo pipefail`: no later command's failure, and no failing side
    of a pipe, is passed over."""
    commands = [
        line.strip()
        for line in script.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert commands[0] == "set -euo pipefail", script.name
    used = {
        word.removeprefix("../")
        for _w, _j, b in _lane_callers()
        # ``run``: the core UI job's opt-in py-spy recorder (ui-e2e-core.yml ``pyspy``).
        for h in ("prepare", "on-failure", "after", "run")
        for word in str(b["with"].get(h, "")).split()
        if word.endswith(".sh")
    }
    used |= {"scripts/ci/lanes/suite-prepare.sh"}  # also the warehouse and salesforce jobs' step
    # ... and what the lane workflow itself runs (the sampler).
    used |= set(
        re.findall(
            r"scripts/ci/lanes/[\w-]+\.sh", (REPO / ".github/workflows/lane.yml").read_text()
        )
    )
    assert str(script.relative_to(REPO)) in used, f"{script.name} is called by no lane"


# What the lane workflow may be handed, by caller. The four every lane kind may need, and the
# live sources' credentials, which ONLY the UI lanes pass: the live cloud warehouses' only the
# nightly warehouse UI job (maintainer 2026-10-29: the core UI lane never touches a live
# warehouse), the live APIs' and SharePoint's the core UI workflow.
_LANE_SECRETS = {
    "ANTHROPIC_API_KEY",
    "OPENROUTER_API_KEY",
    "SP_CERT_P12_BASE64",
}
_WAREHOUSE_SECRETS = {
    "SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD", "SNOWFLAKE_WAREHOUSE",
    "DATABRICKS_SERVER_HOSTNAME", "DATABRICKS_HTTP_PATH", "DATABRICKS_TOKEN",
    "GOOGLE_CLOUD_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS_JSON", "GSHEETS_TEST_SHEET_ID",
    "FABRIC_RESOURCE_GROUP", "FABRIC_CAPACITY_NAME",
    "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "AZURE_TENANT_ID",
}  # fmt: skip
_LIVE_SOURCE_SECRETS = _WAREHOUSE_SECRETS | {
    "SP_TENANT_ID", "SP_CLIENT_ID", "SP_SITE_URL", "SP_CERT_PASSWORD",
    "FREE_ASKAMERICA_KEY", "KAGGLE_API_TOKEN", "STRIPE_API_KEY",
    # SingleStore Cloud shared-tier workspace: a live source, not a warehouse (its spec is in the
    # core-provisioning project, source-to-query-community-ext.spec.ts).
    "SINGLESTORE_HOST", "SINGLESTORE_PORT", "SINGLESTORE_USERNAME", "SINGLESTORE_PASSWORD",
    "SINGLESTORE_DATABASE",
}  # fmt: skip
_WAREHOUSE_UI = ("integration-suite-lanes.yml", "warehouse-ui")


def test_the_lane_workflow_is_passed_its_secrets_by_name():
    """It declares each secret it can be given and inherits none; a lane job reads only what its
    caller passed. The live sources' credentials are passed by the UI lanes alone, and the live
    cloud warehouses' by the nightly warehouse UI job alone (maintainer 2026-10-29: the core UI
    lane never touches a live warehouse)."""
    path = REPO / ".github" / "workflows" / "lane.yml"
    lane = yaml.safe_load(path.read_text())
    declared = set(lane[True]["workflow_call"]["secrets"])
    assert declared == _LANE_SECRETS | _LIVE_SOURCE_SECRETS
    assert set(re.findall(r"secrets\.([A-Z0-9_]+)", path.read_text())) == declared
    assert "toJSON(secrets" not in path.read_text().replace(" ", "")
    for workflow, job, body in _lane_callers():
        passed = body.get("secrets", {})
        assert passed != "inherit", f"{workflow}:{job} hands the lane every secret"
        assert set(passed) <= declared, f"{workflow}:{job}"
        if (workflow, job) == _WAREHOUSE_UI:
            assert set(passed) == _WAREHOUSE_SECRETS, f"{workflow}:{job}"
        elif workflow == "ui-e2e-core.yml":
            # Maintainer 2026-10-29: no live warehouse's credential reaches the core UI lane.
            assert not set(passed) & _WAREHOUSE_SECRETS, f"{workflow}:{job}"
        else:
            assert not set(passed) & _LIVE_SOURCE_SECRETS, f"{workflow}:{job}"
    core_path = REPO / ".github/workflows/ui-e2e-core.yml"
    core = yaml.safe_load(core_path.read_text())["jobs"]
    passed = set(core["playwright"]["secrets"]) | set(core["provisioning"]["secrets"])
    assert _LIVE_SOURCE_SECRETS - _WAREHOUSE_SECRETS <= passed
    # ... nor is declared by it, or named anywhere in it (maintainer 2026-10-29).
    assert not set(re.findall(r"secrets\.([A-Z0-9_]+)", core_path.read_text())) & _WAREHOUSE_SECRETS
    # A secret reaches the lane's own commands and no other step: no action, no upload.
    steps = lane["jobs"]["lane"]["steps"]
    with_secrets = [
        s["name"] for s in steps if any("secrets." in str(v) for v in (s.get("env") or {}).values())
    ]
    assert with_secrets == ["Prepare", "Run lane", "After the lane"]
    assert "env" not in lane["jobs"]["lane"], "a job-level environment reaches every step"


def test_no_step_or_lane_script_prints_its_environment():
    """A secret in a step's environment must not reach the log: no command dumps the
    environment, traces its own expansion, or serialises the secrets context."""
    dump = re.compile(
        r"(^|[;&|]\s*|\$\()\s*(printenv|env)\s*($|[|>;&)])|^\s*set\s*$|\bset -[a-z]*x|"
        r"\bexport -p\b|\bdeclare -x\b|toJSON\(\s*(secrets|env)\b",
        re.M,
    )
    sources = [(where, step.get("run") or "") for where, step in _steps()]
    sources += [(str(p.relative_to(REPO)), p.read_text()) for p in ACTIONS]
    sources += [
        (str(p.relative_to(REPO)), p.read_text())
        for p in sorted((REPO / "scripts" / "ci" / "lanes").iterdir())
        if p.is_file()
    ]
    assert len(sources) > 100
    for where, text in sources:
        code = "\n".join(
            line.split(" #")[0] for line in text.splitlines() if not line.lstrip().startswith("#")
        )
        found = dump.search(code)
        assert not found, f"{where}: {found.group(0)!r}"


def test_the_core_ui_lanes_credential_files_are_private_and_removed():
    def commands(name: str) -> str:
        text = (REPO / "scripts" / "ci" / "lanes" / name).read_text()
        return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

    prepare, after = commands("ui-core-prepare.sh"), commands("ui-core-after.sh")
    assert "umask 077" in prepare and "set +x" in prepare
    assert '"${RUNNER_TEMP:?}/lane-credentials"' in prepare
    # The secret is a variable's value written to a file, never a command's argument or output.
    for line in prepare.splitlines():
        if "_JSON" in line or "_BASE64" in line:
            assert line.strip().startswith(("if [ -n", "printf '%s' \"$")), line
    assert "az login" not in prepare and "az login" not in after
    assert 'rm -rf "${RUNNER_TEMP:?}/lane-credentials"' in after
    # Maintainer 2026-11-10 ("Paid cloud resources"): the Fabric capacity is the run's own --
    # made by the prepare script, deleted (and read back gone) by the after-script whatever the
    # lane's outcome.
    assert 'scripts/fabric_e2e.py up "$GITHUB_ENV"' in prepare
    assert "scripts/fabric_e2e.py down" in after and "suspend_capacity()" not in after
    # REQ-254: the warehouses the cloud-warehouse spec wakes are stopped again, whatever happened.
    assert "stop_warehouse" in after and "suspend_warehouse" in after
    assert "it may be billing" in after
    lane = yaml.safe_load((REPO / ".github/workflows/lane.yml").read_text())["jobs"]["lane"]
    after_step = next(s for s in lane["steps"] if s.get("name") == "After the lane")
    assert "always()" in after_step["if"]


def test_the_warehouse_lane_leaves_every_compute_it_runs_stopped_whatever_happened():
    """REQ-254: a test stops what it started, which does not run when the lane dies or the job is
    cut short -- so the warehouse job itself pauses or stops every billable compute it runs on,
    in steps that run whatever the outcome, and fails when one does not end stopped."""
    job = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())[
        "jobs"
    ]["warehouse"]
    steps = {s.get("name"): s for s in job["steps"]}
    run_lane = [s.get("name") for s in job["steps"]].index("Run lane")
    for name, call in (
        ("Delete this run's Fabric workspace and capacity", "scripts/fabric_e2e.py down"),
        ("Leave the Databricks warehouse stopped", "stop_warehouse"),
        ("Leave the Snowflake warehouse suspended", "suspend_warehouse"),
    ):
        step = steps[name]
        assert [s.get("name") for s in job["steps"]].index(name) > run_lane, name
        if name == "Delete this run's Fabric workspace and capacity":
            # Whenever the step that creates the capacity ran, whatever its outcome (below).
            assert step["if"] == _FABRIC_DOWN_IF, name
        else:
            assert step["if"] == "always()", name
        assert call in step["run"] and "exit 1" in step["run"], name


def test_the_warehouse_lane_creates_its_own_fabric_capacity_before_any_test():
    """Maintainer 2026-11-10 ("Paid cloud resources"): no standing Fabric capacity. The warehouse
    job creates the run's own before the lane runs; the step after it deletes it (above)."""
    job = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())[
        "jobs"
    ]["warehouse"]
    names = [s.get("name") for s in job["steps"]]
    up = names.index("This run's Fabric capacity, workspace and warehouse")
    assert up < names.index("Run lane")
    assert 'scripts/fabric_e2e.py up "$GITHUB_ENV"' in job["steps"][up]["run"]


# Maintainer 2026-11-21: the Fabric workspace and warehouse are the run's own. Their endpoint,
# database and workspace id are written by ``scripts/fabric_e2e.py up`` to $GITHUB_ENV, never read
# from a standing secret.
_FABRIC_RUN_OUTPUTS = ("FABRIC_SQL_SERVER", "FABRIC_DATABASE", "FABRIC_WORKSPACE_ID")


def test_fabric_endpoint_database_and_workspace_are_run_outputs_not_secrets():
    """No workflow passes, declares or reads a standing Fabric workspace, warehouse or endpoint,
    and no step's own environment sets those names: a step-level value would hide the one
    ``up`` wrote to $GITHUB_ENV."""
    for path in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        text = path.read_text()
        for name in _FABRIC_RUN_OUTPUTS:
            assert f"secrets.{name}" not in text, f"{path.name}: secrets.{name}"
    for where, step in _steps():
        assert not set(step.get("env") or {}) & set(_FABRIC_RUN_OUTPUTS), where
    for workflow in ("lane.yml", "integration-suite-lanes.yml"):
        doc = yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text())
        declared = set(doc[True]["workflow_call"].get("secrets") or {})
        assert not declared & set(_FABRIC_RUN_OUTPUTS), workflow
        for job in doc["jobs"].values():
            assert not set(job.get("env") or {}) & set(_FABRIC_RUN_OUTPUTS), workflow


# The delete step's condition: it runs whenever the create step ran, and only then.
_FABRIC_DOWN_IF = (
    'always() && contains(fromJSON(\'["success", "failure", "cancelled"]\'), '
    "steps.fabric-capacity.outcome)"
)


def _fabric_test_files() -> set[str]:
    """The integration test files that reach Fabric: they resume its capacity or connect to its
    SQL endpoint, so each must carry requires_fabric."""
    return {
        str(p.relative_to(REPO))
        for p in (REPO / "tests/integration").glob("test_*.py")
        if re.search(
            r"fabric_capacity|FABRIC_SQL_SERVER|FABRIC_CAPACITY|FABRIC_WORKSPACE", p.read_text()
        )
    }


def _fabric_up_runs(condition: str, tests: str) -> bool:
    """The create step's ``if:`` evaluated for a run's ``inputs.tests``. The condition may only be
    ``inputs.tests == ''`` or'd with ``contains(inputs.tests, '<file>')`` clauses; anything else
    fails here rather than being guessed at."""
    runs = False
    for clause in (c.strip() for c in condition.split("||")):
        if clause == "inputs.tests == ''":
            runs = runs or tests == ""
            continue
        named = re.fullmatch(r"contains\(inputs\.tests, '([^']+)'\)", clause)
        assert named, f"unexpected clause in the Fabric capacity step's condition: {clause!r}"
        runs = runs or named.group(1) in tests
    return runs


def test_the_warehouse_lane_creates_a_fabric_capacity_only_for_a_run_selecting_a_fabric_test():
    """REQ-254: a lane run that selects no Fabric test creates no capacity. The whole lane (no
    inputs.tests) still makes it; a targeted run makes it only when it names a test file that
    reaches Fabric -- every such file, so none runs without one. The delete step runs whenever
    the create step ran, whatever happened, and is skipped with it."""
    job = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())[
        "jobs"
    ]["warehouse"]
    steps = {s.get("name"): s for s in job["steps"]}
    up = steps["This run's Fabric capacity, workspace and warehouse"]
    assert up["id"] == "fabric-capacity"
    condition = up["if"]
    fabric = _fabric_test_files()
    assert fabric, "no integration test reaches Fabric: the condition below would be vacuous"
    assert set(re.findall(r"contains\(inputs\.tests, '([^']+)'\)", condition)) == fabric

    assert _fabric_up_runs(condition, "")
    for f in sorted(fabric):
        assert _fabric_up_runs(condition, f), f
        assert _fabric_up_runs(
            condition, f"tests/integration/test_google_sheets_source_e2e.py {f}::test_x"
        ), f
    # Run 42930869189: a targeted Google Sheets run made (and paid for) a capacity it never used.
    assert not _fabric_up_runs(condition, "tests/integration/test_google_sheets_source_e2e.py")
    assert not _fabric_up_runs(
        condition, "tests/integration/test_metadata_export_purview_e2e.py::test_x"
    )

    assert steps["Delete this run's Fabric workspace and capacity"]["if"] == _FABRIC_DOWN_IF


def test_every_integration_file_reaching_fabric_carries_requires_fabric():
    fabric = _fabric_test_files()
    assert fabric, "no integration test reaches Fabric: the check below would be vacuous"
    for f in sorted(fabric):
        assert "pytest.mark.requires_fabric" in (REPO / f).read_text(), f


def test_the_warehouse_lane_sets_snowflake_auto_suspend_before_any_test():
    """Maintainer 2026-10-29: CI must not run up the warehouse bill. Before any test runs, the
    Snowflake warehouse is set to suspend after 60 idle seconds (a run that dies before its
    teardown cannot leave it billing). No resource monitor: creating one needs ACCOUNTADMIN, which
    the CI user lacks (maintainer 2026-10-29), so the lane never tries."""
    text = (REPO / ".github/workflows/integration-suite-lanes.yml").read_text()
    job = yaml.safe_load(text)["jobs"]["warehouse"]
    names = [s.get("name") for s in job["steps"]]
    steps = {s.get("name"): s for s in job["steps"]}
    auto = steps["Snowflake warehouse suspends after 60 idle seconds"]
    assert names.index(auto["name"]) < names.index("Run lane")
    assert "if" not in auto
    assert "set_auto_suspend" in auto["run"] and "['SNOWFLAKE_WAREHOUSE'], 60)" in auto["run"]
    assert "RESOURCE MONITOR" not in text.upper()
    # The warehouse the steps act on is the secret's, with no default in its place.
    for name in (auto["name"], "Leave the Snowflake warehouse suspended"):
        assert "os.environ['SNOWFLAKE_WAREHOUSE']" in steps[name]["run"], name
        assert "COMPUTE_WH" not in steps[name]["run"], name


def test_the_ui_specs_on_live_warehouses_run_only_in_the_nightly_warehouse_lane():
    """Maintainer 2026-10-29: pushes run only unit tests, lint and requirements checks; the UI
    core lane never touches a live warehouse; the warehouse specs are the Playwright project
    "warehouse", which only the warehouse lane's UI job runs, on the nightly schedule or a
    dispatch that includes the warehouse lane."""
    config = (REPO / "provisa-ui" / "playwright.config.ts").read_text()
    assert 'const WAREHOUSE_SPECS = ["**/source-to-query-cloud-warehouse.spec.ts"];' in config
    core = config[config.index('name: "core",') :]
    core = core[: core.index("},")]
    assert "...WAREHOUSE_SPECS," in core
    assert "grepInvert: [WAREHOUSE_TITLES, ASKAMERICA_TITLES]" in core
    assert 'name: "warehouse",' in config
    workflows = REPO / ".github" / "workflows"
    for path in sorted(workflows.glob("*.yml")):
        if "--project=warehouse" in path.read_text():
            assert path.name == _WAREHOUSE_UI[0], path.name
    lanes = yaml.safe_load((workflows / _WAREHOUSE_UI[0]).read_text())
    job = lanes["jobs"][_WAREHOUSE_UI[1]]
    assert "--project=warehouse" in job["with"]["run"]
    # The warehouse lane's condition, with a targeted warehouse UI run (inputs.ui_specs) as a
    # second way in and a targeted pytest run as the way out.
    assert job["if"] == (
        lanes["jobs"]["warehouse"]["if"]
        .replace("needs.plan.outputs.warehouse == 'true'", "inputs.tests == ''")
        .replace("inputs.include_warehouse", "(inputs.include_warehouse || inputs.ui_specs != '')")
    )
    assert "ui-core-after.sh" in job["with"]["after"]
    # The lanes workflow is started by the nightly schedule and on request (a dispatch on a
    # release branch gates it); never by a push.
    suite = yaml.safe_load((workflows / "integration-suite.yml").read_text())
    assert set(suite[True]) == {"schedule", "workflow_dispatch"}
    core_ui = yaml.safe_load((workflows / "ui-e2e-core.yml").read_text())
    assert set(core_ui[True]) == {"workflow_dispatch", "workflow_call"}
    for name in ("playwright", "provisioning"):
        assert "--project=core" in core_ui["jobs"][name]["with"]["run"], name
        assert "--project=warehouse" not in core_ui["jobs"][name]["with"]["run"], name


def _plan_outputs(tmp_path: Path, ui_specs: str, tests: str) -> tuple[int, dict[str, str]]:
    """Runs the lanes workflow's plan step as the runner would, and reads what it wrote."""
    step = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())[
        "jobs"
    ]["plan"]["steps"][1]
    assert step["id"] == "plan"
    out = tmp_path / "github_output"
    out.write_text("")
    env = {
        **os.environ,
        "LANES": "all",
        "PROVISA_LANE_TESTS": tests,
        "PROVISA_UI_SPECS": ui_specs,
        "PROVISA_INCLUDE_LIVE": ",,,,",
        "GITHUB_OUTPUT": str(out),
    }
    done = subprocess.run(  # noqa: S603 — the workflow's own step, run at the repo root
        ["bash", "-eo", "pipefail", "-c", step["run"]],  # noqa: S607
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )
    lines = [line for line in out.read_text().splitlines() if line]
    return done.returncode, dict(line.split("=", 1) for line in lines)


def _warehouse_ui_args(tmp_path: Path, ui_specs: str) -> list[str]:
    """Runs the warehouse-ui job's command with `npx` standing in, and returns its arguments."""
    job = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())[
        "jobs"
    ]["warehouse-ui"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    npx = bin_dir / "npx"
    npx.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n')
    npx.chmod(0o755)
    # A glob in a spec name stays the name: the job splits on spaces only.
    (tmp_path / "x.spec.ts").write_text("")
    scripts = tmp_path.parent / "scripts"
    if not scripts.exists():
        scripts.symlink_to(REPO / "scripts")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "PROVISA_UI_SPECS": ui_specs}
    done = subprocess.run(  # noqa: S603 — the job's own command
        ["bash", "-eo", "pipefail", "-c", job["with"]["run"]],  # noqa: S607
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.splitlines()


_WAREHOUSE_UI_COMMAND = [
    "playwright",
    "test",
    "--project=warehouse",
    "--global-timeout=3000000",
    "--reporter=line,html,json",
]


def test_a_targeted_warehouse_ui_run_runs_only_the_named_specs_in_the_warehouse_project(
    tmp_path,
):
    """REQ-1742, REQ-1989: every test has a CI path that runs it on its own. The google_sheets
    case of source-to-query-special-cases.spec.ts is collected only by the "warehouse" project,
    which ran only whole. `ui_specs` names Playwright file filters: the run is the warehouse-ui
    job alone, on those specs; empty, every job behaves as before."""
    workflows = REPO / ".github" / "workflows"
    caller = yaml.safe_load((workflows / "integration-suite.yml").read_text())
    dispatch = caller[True]["workflow_dispatch"]["inputs"]["ui_specs"]
    assert dispatch["default"] == "" and dispatch["required"] is False
    lanes_call = caller["jobs"]["lanes"]
    assert lanes_call["with"]["ui_specs"] == "${{ inputs.ui_specs || '' }}"
    # The turn it takes, the full runs': test_ci_suite_queue.py evaluates the lanes job's group.
    lanes = yaml.safe_load((workflows / "integration-suite-lanes.yml").read_text())
    declared = lanes[True]["workflow_call"]["inputs"]["ui_specs"]
    assert declared == {"type": "string", "required": False, "default": ""}

    # The plan: a targeted UI run plans no suite, cluster or live pytest lane, and is refused
    # beside `tests`; without it the plan is the runner's, as before.
    code, planned = _plan_outputs(tmp_path, "e2e/source-to-query-special-cases.spec.ts", "")
    assert code == 0
    live = ("warehouse", "salesforce", "athena", "servicenow", "microsoft_365", "google_workspace")
    assert planned == {
        "matrix": '{"include":[]}',
        "suite": "false",
        "cluster": "false",
        **{lane: "false" for lane in live},
    }
    code, _ = _plan_outputs(tmp_path, "e2e/x.spec.ts", "tests/integration/test_x.py")
    assert code == 1
    code, planned = _plan_outputs(tmp_path, "", "")
    assert code == 0
    assert planned["suite"] == "true" and planned["cluster"] == "true"
    assert json.loads(planned["matrix"])["include"]

    # Every job but the plan, the warehouse UI job and the report is off when the plan is so.
    jobs = lanes["jobs"]
    assert jobs["trino-plugins"]["if"] == "inputs.ui_specs == ''"
    for name, job in jobs.items():
        if name in ("plan", "trino-plugins", "pgwire-bundles", "warehouse-ui", "report"):
            continue
        gated = [o for o in planned if f"needs.plan.outputs.{o} == 'true'" in job["if"]]
        assert gated, name
    wui = jobs["warehouse-ui"]
    assert "inputs.ui_specs != ''" in wui["if"] and "inputs.tests == ''" in wui["if"]
    assert "PROVISA_UI_SPECS=${{ inputs.ui_specs }}" in wui["with"]["env"].splitlines()

    # The command: empty runs the whole project; named specs are passed as they are.
    assert _warehouse_ui_args(tmp_path / "whole", "") == _WAREHOUSE_UI_COMMAND
    named = "e2e/source-to-query-special-cases.spec.ts *.spec.ts"
    assert _warehouse_ui_args(tmp_path / "named", named) == [*_WAREHOUSE_UI_COMMAND, *named.split()]


# The calls that stop the live compute every run shares (tests/integration/databricks_warehouse.py,
# snowflake_warehouse.py, fabric_capacity.py), and the credentials that reach it.
_SHARED_COMPUTE_STOPS = (
    "stop_warehouse",
    "suspend_warehouse",
    "ensure_capacity_paused",
    "scripts/fabric_e2e.py down",
)
_SHARED_COMPUTE_SECRETS = ("DATABRICKS_TOKEN", "SNOWFLAKE_PASSWORD", "FABRIC_CAPACITY_NAME")


def _stops_shared_compute(body: dict) -> bool:
    """A job that stops the shared live compute: in a step of its own, or through the `after`
    script of the lane workflow it calls, when it is passed the credentials that reach it."""
    if any(
        call in (step.get("run") or "")
        for step in body.get("steps") or []
        for call in _SHARED_COMPUTE_STOPS
    ):
        return True
    after = (body.get("with") or {}).get("after") or ""
    script = re.search(r"scripts/ci/lanes/[\w.-]+\.sh", after)
    if script is None:
        return False
    stops = any(call in (REPO / script.group(0)).read_text() for call in _SHARED_COMPUTE_STOPS)
    passed = body.get("secrets") or {}
    return stops and any(passed.get(name) for name in _SHARED_COMPUTE_SECRETS)


def test_jobs_that_stop_shared_live_compute_never_run_side_by_side():
    """REQ-254. Two runs on the same live warehouse fought: one run's stop took it from under the
    other's tests, and the other's queries restarted it, so the stop failed (run 40861830409's
    after-script: "RUNNING after 600s, not STOPPED" while run 40861827715's warehouse lane used
    it). Every job that stops the shared compute takes one repo-wide concurrency group that waits
    and never cancels (a cancelled run would still hold the compute it woke until its own stop),
    and keeps every waiting run."""
    stoppers = {
        f"{workflow}:{job}": body for workflow, job, body in _jobs() if _stops_shared_compute(body)
    }
    # Maintainer 2026-10-29: the core UI lane (ui-e2e-core.yml) is passed no warehouse's
    # credentials and stops nothing; the nightly warehouse UI job took its place.
    assert set(stoppers) == {
        "integration-suite-lanes.yml:warehouse",
        "integration-suite-lanes.yml:warehouse-ui",
    }
    for where, body in stoppers.items():
        group = body.get("concurrency")
        assert isinstance(group, dict), f"{where} takes no concurrency group"
        assert group.get("group") == "live-cloud-warehouses", where
        assert group.get("cancel-in-progress") in (None, False), where
        assert group.get("queue") == "max", where
    # Both core UI jobs run the same after-script, but are passed none of the compute's
    # credentials (maintainer 2026-10-29), so they stop nothing and run beside the others.
    core = yaml.safe_load((REPO / ".github/workflows/ui-e2e-core.yml").read_text())["jobs"]
    for job in ("playwright", "provisioning"):
        assert "ui-core-after.sh" in core[job]["with"]["after"], job
        assert not _stops_shared_compute(core[job]), job
        assert "concurrency" not in core[job], job


def test_no_two_lanes_share_a_name_or_an_artifact():
    names = [b["with"]["name"] for _w, _j, b in _lane_callers()]
    assert len(names) == len(set(names)), names
    artifacts = [b["with"].get("artifact-name") for _w, _j, b in _lane_callers()]
    explicit = [a for a in artifacts if a]
    assert len(explicit) == len(set(explicit)), explicit


def test_reusable_workflows_nest_no_deeper_than_github_allows():
    calls = {}
    for workflow, _job, body in _jobs():
        target = body.get("uses") or ""
        if target.startswith("./.github/workflows/"):
            calls.setdefault(workflow, set()).add(target.rsplit("/", 1)[-1])

    def depth(workflow: str, seen: tuple = ()) -> int:
        assert workflow not in seen, f"cycle through {workflow}"
        return 1 + max((depth(c, (*seen, workflow)) for c in calls.get(workflow, ())), default=0)

    # A caller and the workflows nested under it: four levels in all.
    assert max(depth(w) for w in calls) <= 4


# --- the release: an orchestrator and its legs (stage 3) ------------------------------------------

_RELEASE = REPO / ".github" / "workflows" / "build-dmg.yml"
_LEAVES_THE_RUN = re.compile(
    r"gh release (upload|edit|create|view)|softprops/action-gh-release|pypi-publish|"
    r"attest-build-provenance|docker/login-action|\./\.github/actions/ensure-release|twine upload|"
    r"\./\.github/actions/attach-release-assets|"
    r"docker push|oras push|skopeo copy|crane push|provisa connector push|--registry-password-env|"
    r"actions/deploy-pages"
)


#: The orchestrator's own jobs, not legs: PyPI trusted publishing does not accept a token issued
#: to a reusable workflow (pypa/gh-action-pypi-publish#166). Every Python package of the release
#: goes to PyPI (maintainer 2026-12-01: `pip install provisa` pulls only from PyPI).
_RELEASE_PYPI = (
    "publish-pypi",
    "publish-python-runtime-pypi",
    "publish-spacy-model-pypi",
    "publish-provisa-pypi",
)
#: REQ-2006: the demo image prebuilt built and kept in the run, which the orchestrator pushes
#: itself, after every leg.
_RELEASE_IMAGE_PUSHES = ("publish-demo-image",)
#: REQ-2071: provisa pins provisa-notebook at its own version, so the server goes up after it.
_RELEASE_PYPI_AFTER: dict[str, set[str]] = {"publish-provisa-pypi": {"publish-pypi"}}
#: REQ-2269: the install test, a leg run on a dry run and on a release alike, given only the
#: version. REQ-1989 (amended 2026-12-08): every PyPI job needs it and the full-set gate green.
_RELEASE_INSTALL_TEST = {"install-host"}
_RELEASE_FULL_SET = "full-set"
#: REQ-1989: the orchestrator's first job refuses a version that is not a release tag, in seconds,
#: so a bad dispatch does not fail at the end of the two-hour build.
_RELEASE_VERSION_CHECK = "version-check"
#: What the publish jobs upload: this run's builds, or (publish_from_run) an earlier run's, checked
#: by scripts/ci/publish_from_run.py, with the spaCy model rebuilt here.
_RELEASE_SOURCE = "publish-source"
#: REQ-1989 (amended 2026-12-17): where each leg built in a run that builds only some legs (the
#: legs input) takes the artifacts of a leg it reads and that run does not build.
_RELEASE_LEG_INPUTS = "leg-inputs"
#: REQ-1989 (amended 2026-12-17): a release publishing earlier runs' builds (publish_from_run)
#: skips every build leg, and each leg is what attaches its assets to the draft; this job creates
#: the draft and attaches those runs' assets before anything that cannot be taken back runs (518,
#: run 50188087405: PyPI and the images went out, then "release not found").
_RELEASE_ATTACH = "attach-from-run"
#: What the packages leg does only on a release, for a dry run's packages: the reports and source
#: distributions on the draft and the JDBC driver's attestation (test_release_integrity.py).
_RELEASE_RECORDS = "attach-records"
#: REQ-1989: the extension packages' files the dry runs built (the prebuilt leg's DuckDB extensions,
#: build-pg-extensions.yml's dry run), on the draft before attach-from-run checks it
#: (test_release_extensions_from_dry_run.py).
_RELEASE_EXTENSIONS = "attach-extensions"
#: Every orchestrator job that is not a leg.
_RELEASE_OWN = (
    *_RELEASE_PYPI,
    *_RELEASE_IMAGE_PUSHES,
    _RELEASE_FULL_SET,
    _RELEASE_VERSION_CHECK,
    _RELEASE_SOURCE,
    _RELEASE_LEG_INPUTS,
    _RELEASE_ATTACH,
    _RELEASE_RECORDS,
    _RELEASE_EXTENSIONS,
)
_RELEASE_PUBLISH = (
    "${{ inputs.publish == true && github.ref_type == 'tag' && github.ref_name == inputs.version }}"
)
#: A publish job's gate: the release expression, never after a cancel, the full set green
#: (REQ-1989, amended 2026-12-17: every job that publishes anything needs the gate first; 518's
#: demo image went out with the gate red), its source checked, and either publish_from_run with the
#: earlier runs' assets on the draft (the build legs skipped) or no job it needs failed or
#: cancelled (this run's builds; a PyPI job names the install test). Not success(): the attach job
#: it needs is skipped on a run that builds.
_RELEASE_PUBLISH_JOB = _RELEASE_PUBLISH.removesuffix(" }}") + " && !cancelled()"
_RELEASE_GATE_GREEN = f" && needs.{_RELEASE_FULL_SET}.result == 'success'"
_RELEASE_SOURCE_GREEN = f" && needs.{_RELEASE_SOURCE}.result == 'success'"
_RELEASE_ATTACHED = (
    f"(inputs.publish_from_run != '' && needs.{_RELEASE_ATTACH}.result == 'success')"
)
_RELEASE_NONE_FAILED = (
    " && !contains(needs.*.result, 'failure') && !contains(needs.*.result, 'cancelled')"
)
_RELEASE_IMAGE_PUSH_END = (
    _RELEASE_SOURCE_GREEN
    + f" && ({_RELEASE_ATTACHED} || (inputs.publish_from_run == ''{_RELEASE_NONE_FAILED})) }}}}"
)
_RELEASE_PYPI_END = (
    _RELEASE_SOURCE_GREEN
    + f" && ({_RELEASE_ATTACHED} || (inputs.publish_from_run == ''"
    + f" && needs.install-host.result == 'success'{_RELEASE_NONE_FAILED})) }}}}"
)
#: The legs each leg reads the artifacts of: its needs among the legs.
_RELEASE_LEG_READS = {
    "python-runtime": (),
    "prebuilt": (),
    "packages": (),
    "macos": ("prebuilt",),
    "windows": ("prebuilt", "python-runtime"),
    "linux": ("prebuilt",),
    "install-host": ("prebuilt", "packages"),
}
#: The run a publish job takes each leg's artifacts from (publish-source's outputs).
_RELEASE_SOURCE_OF = {
    "publish-pypi": "installed",
    "publish-python-runtime-pypi": "python_runtime",
    "publish-provisa-pypi": "installed",
    "publish-demo-image": "installed",
}


def _release_leg_if(job: str) -> str:
    """A build leg's gate (REQ-1989, amended 2026-12-17): built only when the run publishes its own
    builds and names it in legs (every leg when legs is empty); a leg it reads must pass when built
    here, or be skipped (not named) and read from its latest green build (leg-inputs)."""
    named = (
        f"inputs.publish_from_run == '' && contains(needs.{_RELEASE_VERSION_CHECK}.outputs.legs,"
        f" ' {job} ')"
    )
    reads = _RELEASE_LEG_READS[job]
    if not reads:
        return f"${{{{ {named} }}}}"
    passed = "".join(
        f" && (needs.{leg}.result == 'success' || needs.{leg}.result == 'skipped')" for leg in reads
    )
    return (
        f"${{{{ !cancelled() && {named} && needs.{_RELEASE_LEG_INPUTS}.result == 'success'"
        f"{passed} }}}}"
    )


def _release_from_run(output: str) -> dict:
    """A publish job's download of a leg's artifact: this run's, or the run publish-source names."""
    return {
        "run-id": f"${{{{ needs.{_RELEASE_SOURCE}.outputs.{output} || github.run_id }}}}",
        "github-token": (
            f"${{{{ needs.{_RELEASE_SOURCE}.outputs.{output} != '' && github.token || '' }}}}"
        ),
    }


def _version_check_step() -> dict:
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    assert _RELEASE_VERSION_CHECK in jobs, f"build-dmg.yml has no {_RELEASE_VERSION_CHECK} job"
    steps = jobs[_RELEASE_VERSION_CHECK]["steps"]
    assert len(steps) == 2, steps
    return steps[0]


def _legs_check_step() -> dict:
    steps = yaml.safe_load(_RELEASE.read_text())["jobs"][_RELEASE_VERSION_CHECK]["steps"]
    assert steps[1]["id"] == "legs", steps[1]
    return steps[1]


def _run_legs_check(legs: str, from_run: str = "") -> tuple[subprocess.CompletedProcess, dict]:
    """The legs check run on ``legs``, and the outputs it writes."""
    step = _legs_check_step()
    assert step["env"] == {
        "LEGS": "${{ inputs.legs }}",
        "FROM_RUN": "${{ inputs.publish_from_run }}",
    }
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        out.write_text("")
        result = subprocess.run(  # nosec B603 B607 - the step's own script, a fixed bash argv
            ["bash", "-e", "-c", step["run"]],
            env={
                "PATH": os.environ["PATH"],
                "LEGS": legs,
                "FROM_RUN": from_run,
                "GITHUB_OUTPUT": str(out),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        written = dict(line.split("=", 1) for line in out.read_text().splitlines())
    return result, written


def _run_version_check(version: str) -> subprocess.CompletedProcess:
    step = _version_check_step()
    assert step["env"] == {"VERSION": "${{ inputs.version }}"}
    return subprocess.run(  # nosec B603 B607 - the step's own script, a fixed bash argv
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": os.environ["PATH"], "VERSION": version},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_release_checks_its_version_first_and_every_job_waits_for_it():
    """REQ-1989: a dry run dispatched with "0.1.0-alpha.519" (no leading v) failed only at the end
    of the build. The version check is the orchestrator's first job, needs nothing, checks out
    nothing, and every other job reaches it through its needs."""
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    assert next(iter(jobs)) == _RELEASE_VERSION_CHECK
    check = jobs[_RELEASE_VERSION_CHECK]
    assert "needs" not in check and "if" not in check and "uses" not in check
    assert check["permissions"] == {}
    assert check["timeout-minutes"] <= 2

    def needs(job: str) -> set[str]:
        given = jobs[job].get("needs", [])
        return {given} if isinstance(given, str) else set(given)

    def reaches(job: str) -> set[str]:
        seen: set[str] = set()
        todo = list(needs(job))
        while todo:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                todo.extend(needs(name))
        return seen

    for job in jobs:
        if job == _RELEASE_VERSION_CHECK:
            continue
        assert _RELEASE_VERSION_CHECK in reaches(job), f"{job} does not wait for the version check"
    # The jobs that need nothing else name it directly.
    roots = {
        job
        for job in jobs
        if job != _RELEASE_VERSION_CHECK and needs(job) <= {_RELEASE_VERSION_CHECK}
    }
    assert roots == {
        "python-runtime",
        "prebuilt",
        "packages",
        _RELEASE_FULL_SET,
        _RELEASE_SOURCE,
        _RELEASE_LEG_INPUTS,
    }
    for job in roots:
        assert needs(job) == {_RELEASE_VERSION_CHECK}, job


@pytest.mark.parametrize(
    "version",
    ["v0.1.0-alpha.519", "v0.1.0-beta.2", "v1.12.3-rc.10", "v2.0.0"],
)
def test_the_version_check_accepts_a_release_tag(version):
    result = _run_version_check(version)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::error::" not in result.stdout


@pytest.mark.parametrize(
    "version",
    [
        "0.1.0-alpha.519",
        "",
        "v0.1.0-alpha",
        "v0.1-alpha.1",
        "v0.1.0-gamma.1",
        "v0.1.0-alpha.519 ",
        "release/v0.1.0-alpha.519",
        "main",
    ],
)
def test_the_version_check_refuses_anything_else_naming_the_value(version):
    result = _run_version_check(version)
    assert result.returncode != 0
    assert result.stdout.startswith("::error::"), result.stdout
    assert f"'{version}'" in result.stdout


def test_the_version_check_agrees_with_the_cut():
    """The cut (scripts/release_cut_check.py) and the build accept the same tags."""
    cut = _script("release_cut_check").VERSION
    for version in (
        "v0.1.0-alpha.519",
        "v0.1.0-beta.2",
        "v0.1.0-rc.1",
        "v3.4.5",
        "0.1.0-alpha.519",
        "v0.1.0-alpha",
        "v0.1.0-gamma.1",
        "v0.1.0.1",
    ):
        accepted = _run_version_check(version).returncode == 0
        assert accepted == bool(cut.match(version)), version


def _release_legs() -> dict[str, tuple[str, dict]]:
    """{orchestrator job: (leg file, parsed leg)}."""
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    legs = {}
    for job, body in jobs.items():
        if job in _RELEASE_OWN:
            continue
        assert body["uses"].startswith("./.github/workflows/release-"), f"{job} is not a leg"
        name = body["uses"].rsplit("/", 1)[-1]
        legs[job] = (name, yaml.safe_load((REPO / ".github" / "workflows" / name).read_text()))
    return legs


def test_the_release_orchestrator_calls_legs_and_publishes_to_pypi_itself():
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    pypi = {job: jobs.pop(job) for job in _RELEASE_PYPI}
    image_pushes = {job: jobs.pop(job) for job in _RELEASE_IMAGE_PUSHES}
    full_set = jobs.pop(_RELEASE_FULL_SET)
    jobs.pop(_RELEASE_VERSION_CHECK)
    jobs.pop(_RELEASE_SOURCE)
    jobs.pop(_RELEASE_LEG_INPUTS)
    jobs.pop(_RELEASE_ATTACH)
    jobs.pop(_RELEASE_RECORDS)
    jobs.pop(_RELEASE_EXTENSIONS)
    assert full_set["if"] == (
        _RELEASE_PUBLISH.removesuffix(" }}")
        + f" && needs.{_RELEASE_VERSION_CHECK}.outputs.partial != 'true' }}}}"
    )
    # The install test runs on a release too: it takes the version, and the run whose prebuilt
    # inputs and packages it installs when they are not built here (REQ-1989, amended 2026-12-17).
    for job in _RELEASE_INSTALL_TEST:
        assert jobs[job]["if"] == _release_leg_if(job), job
        assert jobs.pop(job)["with"] == {
            "version": "${{ inputs.version || github.ref_name }}",
            "run_id": f"${{{{ needs.{_RELEASE_LEG_INPUTS}.outputs.install_run }}}}",
        }
    for job, body in jobs.items():
        if job != "publish":
            assert body["if"] == _release_leg_if(job), job
    given = {
        job: {k: v for k, v in body["with"].items() if not k.endswith("_run")}
        for job, body in jobs.items()
    }
    first = next(iter(given.values()))
    assert set(first) == {"version", "publish"}
    assert all(w == first for w in given.values()), "the legs are not built for one version"
    assert first["version"] == "${{ inputs.version || github.ref_name }}"
    # A run publishes only when started on the tag it names; a pushed tag starts nothing.
    assert first["publish"] == _RELEASE_PUBLISH
    trigger = yaml.safe_load(_RELEASE.read_text())[True]
    assert "push" not in trigger
    assert trigger["workflow_dispatch"]["inputs"]["publish"]["default"] is False
    for body in jobs.values():
        assert "steps" not in body and body.get("secrets") != "inherit"
    builds = set(jobs) - {"publish"}
    gates = _RELEASE_INSTALL_TEST | {_RELEASE_FULL_SET}
    # PyPI's jobs: the checkout of the digest check, a download of the run's dists, the check and
    # the upload, gated as the legs' publications are and on the install test and the full set
    # (REQ-1989, amended 2026-12-08), holding only the OIDC token and reads of the repository and
    # of the run its builds come from, after every build leg (success() over its needs: the
    # install test among them) or, publishing an earlier run's builds, after the source check.
    for job, body in pypi.items():
        after = "".join(
            f" && needs.{other}.result == 'success'"
            for other in sorted(_RELEASE_PYPI_AFTER.get(job, set()))
        )
        assert body["if"] == (
            _RELEASE_PUBLISH_JOB + _RELEASE_GATE_GREEN + after + _RELEASE_PYPI_END
        ), job
        assert set(body["needs"]) == (
            builds
            | gates
            | {_RELEASE_SOURCE, _RELEASE_ATTACH}
            | _RELEASE_PYPI_AFTER.get(job, set())
        ), job
        assert body["permissions"] == {
            "contents": "read",
            "id-token": "write",
            "actions": "read",
        }, job
        uses = [str(step.get("uses", "")) for step in body["steps"]]
        assert [u for u in uses if u] == [
            "actions/checkout@v4",
            "actions/download-artifact@v4",
            "pypa/gh-action-pypi-publish@release/v1",
        ], job
    # The demo image's push: gated the same way, on the full set too, after every build leg,
    # holding only what a push to the registry needs.
    for job, image_push in image_pushes.items():
        assert image_push["if"] == (
            _RELEASE_PUBLISH_JOB + _RELEASE_GATE_GREEN + _RELEASE_IMAGE_PUSH_END
        ), job
        assert set(image_push["needs"]) == (
            builds | {_RELEASE_FULL_SET, _RELEASE_SOURCE, _RELEASE_ATTACH}
        ), job
        assert image_push["permissions"] == {
            "contents": "read",
            "packages": "write",
            "actions": "read",
        }, job
    assert set(jobs["publish"]["needs"]) == (
        builds
        | gates
        | set(pypi)
        | set(_RELEASE_IMAGE_PUSHES)
        | {_RELEASE_SOURCE, _RELEASE_EXTENSIONS, _RELEASE_ATTACH, _RELEASE_RECORDS}
    )
    # The undraft and the leg's image pushes: never on a release whose full set is not green.
    assert jobs["publish"]["if"] == (
        "${{ !cancelled() && !contains(needs.*.result, 'failure')"
        " && !contains(needs.*.result, 'cancelled')"
        f" && needs.{_RELEASE_SOURCE}.result == 'success'"
        f" && (needs.{_RELEASE_FULL_SET}.result == 'success'"
        f" || !({_RELEASE_PUBLISH.removeprefix('${{ ').removesuffix(' }}')})) }}}}"
    )


def test_a_release_can_publish_an_earlier_runs_builds_without_building_again():
    """Release 516 (run 48795516364) built every asset and only its PyPI uploads failed. A release
    dispatched with publish_from_run=<that run's id> builds nothing: every build leg is skipped, the
    source check (scripts/ci/publish_from_run.py) proves that run built this version with every
    build leg and the install test green, and each publish job downloads that run's artifacts
    (actions: read). The full-set gate and the release expression still hold. The spaCy model,
    whose metadata fix needs a rebuild, is rebuilt by the source job, which holds no OIDC token,
    under its own artifact names; the PyPI uploads keep skip-existing."""
    workflow = yaml.safe_load(_RELEASE.read_text())
    given = workflow[True]["workflow_dispatch"]["inputs"]["publish_from_run"]
    assert given["type"] == "string" and given["default"] == "" and not given["required"]
    jobs = workflow["jobs"]
    builds = {job for job, body in jobs.items() if job not in _RELEASE_OWN and job != "publish"}
    assert builds >= {"python-runtime", "prebuilt", "packages", "macos", "install-host"}
    for job in builds:
        assert "inputs.publish_from_run == ''" in jobs[job]["if"], job
    assert jobs[_RELEASE_LEG_INPUTS]["if"] == "${{ inputs.publish_from_run == '' }}"

    src = jobs[_RELEASE_SOURCE]
    assert src["needs"] == _RELEASE_VERSION_CHECK
    assert src["permissions"] == {"contents": "read", "actions": "read"}
    steps = src["steps"]
    assert all(step["if"] == "inputs.publish_from_run != ''" for step in steps), steps
    runs = "\n".join(str(step.get("run", "")) for step in steps)
    assert "scripts/ci/publish_from_run.py publish" in runs
    assert '--runs "$FROM_RUN"' in runs and '--sha "$GITHUB_SHA"' in runs
    # The run each publish job downloads from: the prebuilt inputs and packages the install test
    # installed, and the Python runtime wheels (REQ-1989, amended 2026-12-17).
    [check] = [s for s in steps if "publish_from_run.py" in str(s.get("run", ""))]
    assert check["id"] == "source" and '>> "$GITHUB_OUTPUT"' in check["run"]
    assert src["outputs"] == {
        "installed": "${{ steps.source.outputs.prebuilt }}",
        "python_runtime": "${{ steps.source.outputs.python_runtime }}",
        # The legs whose assets the attach job puts on the draft (REQ-1989, amended 2026-12-17).
        **{leg: f"${{{{ steps.source.outputs.{leg} }}}}" for leg in _RELEASE_ATTACHED_LEGS},
        # Whether those packages come from a dry run, which attached and signed nothing.
        "packages_dry_run": "${{ steps.source.outputs.packages_dry_run }}",
        # build-pg-extensions.yml's run, whose files attach-extensions puts on the draft.
        "pg_ext": "${{ steps.source.outputs.pg_ext }}",
    }
    assert "packaging/spacy-model/repack.py" in runs
    assert "stage_local_registries.py record" in runs
    assert not _LEAVES_THE_RUN.search(runs)
    # A release only: publish_from_run on a dry run or a branch is refused.
    [check] = [s for s in steps if "publish_from_run.py" in str(s.get("run", ""))]
    assert check["env"]["PUBLISHING"] == _RELEASE_PUBLISH
    assert '[ "$PUBLISHING" = true ]' in check["run"]
    uploads = [s["with"]["name"] for s in steps if "upload-artifact" in str(s.get("uses", ""))]
    assert uploads == [
        "provisa-spacy-model-rebuilt-dist-sha256",
        "provisa-spacy-model-rebuilt-dist",
    ]
    checkout = steps[0]
    assert checkout["uses"] == "actions/checkout@v4" and checkout["with"]["fetch-depth"] == 0

    downloads = 0
    for job in (*_RELEASE_PYPI, *_RELEASE_IMAGE_PUSHES):
        for step in jobs[job]["steps"]:
            if step.get("uses") != "actions/download-artifact@v4":
                continue
            downloads += 1
            if job == "publish-spacy-model-pypi":
                # This run's: the packages leg's build, or the source job's rebuild.
                assert "run-id" not in step["with"] and "github-token" not in step["with"]
                assert step["with"]["pattern"] == (
                    "{provisa-spacy-model-dist,provisa-spacy-model-dist-sha256,"
                    "provisa-spacy-model-rebuilt-dist,provisa-spacy-model-rebuilt-dist-sha256}"
                )
            else:
                wanted = _release_from_run(_RELEASE_SOURCE_OF[job])
                assert {k: step["with"].get(k) for k in wanted} == wanted, (job, step["name"])
        if job in _RELEASE_PYPI:
            [upload] = [s for s in jobs[job]["steps"] if "pypi-publish" in str(s.get("uses"))]
            assert upload["with"]["skip-existing"] is True, job
    assert downloads == 5, downloads


def _publish_from_run():
    return _script_at(REPO / "scripts" / "ci" / "publish_from_run.py")


def _script_at(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_legs_input_builds_only_the_named_legs():
    """REQ-1989 (amended 2026-12-17, A PACKAGING ERROR THAT NEEDS NO CODE FIX IS RESOLVED
    SURGICALLY): 518's dry run was red only on the macOS DMG heap limit and one smoke check, and
    the workflow could only build every leg again. The legs input names the legs a run builds
    (empty: every leg); each leg's `if` looks itself up in the checked list, so a leg not named is
    skipped cleanly, and a leg it reads, when not built here, is read from its latest green build
    (leg-inputs). The legs are scripts/ci/publish_from_run.py's, under the names it judges by."""
    workflow = yaml.safe_load(_RELEASE.read_text())
    given = workflow[True]["workflow_dispatch"]["inputs"]["legs"]
    assert given["type"] == "string" and given["default"] == "" and not given["required"]
    jobs = workflow["jobs"]
    script = _publish_from_run()
    builds = {job for job in jobs if job not in _RELEASE_OWN and job != "publish"}
    assert builds == set(script.LEGS) == set(_RELEASE_LEG_READS)
    assert {leg: reads for leg, reads in _RELEASE_LEG_READS.items() if reads} == script.INPUTS
    for job in builds:
        body = jobs[job]
        assert body["if"] == _release_leg_if(job), job
        assert body["name"].startswith(script.LEGS[job]), job
        needs = body["needs"] if isinstance(body["needs"], list) else [body["needs"]]
        reads = _RELEASE_LEG_READS[job]
        if not reads:
            assert needs == [_RELEASE_VERSION_CHECK], job
            assert body["name"] == script.LEGS[job], job
            continue
        assert needs == [_RELEASE_VERSION_CHECK, _RELEASE_LEG_INPUTS, *reads], job
        # Where it reads each leg it needs from: empty when built here (leg-inputs).
        passed = {k: v for k, v in body["with"].items() if k.endswith("_run") or k == "run_id"}
        if job == "install-host":
            expected = {"run_id": f"${{{{ needs.{_RELEASE_LEG_INPUTS}.outputs.install_run }}}}"}
            # The release publishes the prebuilt inputs and packages the install test installed:
            # its job names their run when not this one.
            assert body["name"] == (
                script.LEGS[job]
                + f"${{{{ needs.{_RELEASE_LEG_INPUTS}.outputs.install_run != '' && format(' (run"
                + f" {{0}})', needs.{_RELEASE_LEG_INPUTS}.outputs.install_run) || '' }}}}"
            )
        else:
            expected = {
                f"{leg.replace('-', '_')}_run": (
                    f"${{{{ needs.{_RELEASE_LEG_INPUTS}.outputs.{leg.replace('-', '_')}_run }}}}"
                )
                for leg in reads
            }
            assert body["name"] == script.LEGS[job], job
        assert passed == expected, job
    # The checked list's own names are the legs.
    known = re.search(r"known=\(([^)]*)\)", _legs_check_step()["run"]).group(1).split()
    assert known == list(script.LEGS)


@pytest.mark.parametrize(
    ("legs", "built", "partial"),
    [
        ("", " python-runtime prebuilt packages macos windows linux install-host ", "false"),
        ("macos", " macos ", "true"),
        ("linux,macos", " linux macos ", "true"),
        ("install-host  prebuilt, packages", " install-host prebuilt packages ", "true"),
    ],
)
def test_the_legs_check_lists_the_named_legs_for_each_legs_if(legs, built, partial):
    result, written = _run_legs_check(legs)
    assert result.returncode == 0, result.stdout + result.stderr
    assert written == {"legs": built, "partial": partial}


@pytest.mark.parametrize(
    ("legs", "from_run", "message"),
    [
        ("mac", "", "'mac' is not a leg: the legs are python-runtime prebuilt"),
        ("linux install", "", "'install' is not a leg"),
        ("macos", "123", "legs and publish_from_run together"),
    ],
)
def test_the_legs_check_refuses_an_unknown_leg_or_legs_beside_publish_from_run(
    legs, from_run, message
):
    result, written = _run_legs_check(legs, from_run)
    assert result.returncode != 0
    assert result.stdout.startswith("::error::") and message in result.stdout, result.stdout
    assert written == {}


#: The legs whose assets a publish_from_run release attaches (publish-source's outputs; the
#: prebuilt leg's is ``installed``, the run the install test installed).
_RELEASE_ATTACHED_LEGS = ("packages", "macos", "windows", "linux")
_RELEASE_WORKFLOWS = REPO / ".github" / "workflows"
#: Each artifact pattern the attach job downloads, by the leg that built it.
_RELEASE_ATTACH_ARTIFACTS = {
    "prebuilt": {
        "plugins-tarball",
        "docker-images-trino",
        "docker-images-trino-amd64",
        "trino-tier-images-tarball",
        "obs-images-tarball",
        "demo-images-tarball",
        "core-images-tarball",
        "core-images-amd64-tarball",
        "provisa-duckdb-ext-wheels",
    },
    "packages": {
        "python-client-dist",
        "provisa-notebook-dist",
        "sdk-python-dist",
        "provisa-pyspark-dist",
        "sdk-typescript-dist",
        "agent-react-dist",
        "vscode-extension-vsix",
        "jdbc-jar",
        "provisa-wheel-*-dist",
    },
    "macos": {"macos-*-dist"},
    "windows": {"windows-*-dist"},
    "linux": {"linux-dist"},
}


#: REQ-1989 (amended 2026-12-17): the attach job is a reusable workflow, called by build-dmg.yml
#: and dispatched by hand for a release whose tag holds a build-dmg.yml that attaches nothing (518).
_RELEASE_ATTACH_WORKFLOW = _RELEASE_WORKFLOWS / "release-attach-from-run.yml"


def _attach_workflow() -> dict:
    assert _RELEASE_ATTACH_WORKFLOW.is_file(), f"{_RELEASE_ATTACH_WORKFLOW.name} is missing"
    return yaml.safe_load(_RELEASE_ATTACH_WORKFLOW.read_text())


def _attach_job() -> dict:
    jobs = _attach_workflow()["jobs"]
    assert list(jobs) == ["attach", "publish"], list(jobs)
    return jobs["attach"]


def _attach_step() -> dict:
    [step] = [s for s in _attach_job()["steps"] if s.get("id") == "attach"]
    return step


_RELEASE_PUBLISH_WORKFLOW = "release-publish.yml"


def _undraft_step() -> dict:
    """The only undraft of any workflow: release-publish.yml's publish-release step."""
    publish = yaml.safe_load((_RELEASE_WORKFLOWS / _RELEASE_PUBLISH_WORKFLOW).read_text())
    [step] = [
        s for s in publish["jobs"]["publish-release"]["steps"] if "CHANNEL" in s.get("env", {})
    ]
    return step


def _channel_rule(run: str) -> list[str]:
    """The ``case "$CHANNEL"`` block of a step's script, line by line."""
    lines = [line.strip() for line in run.splitlines()]
    start = lines.index('case "$CHANNEL" in')
    return lines[start : lines.index("esac", start) + 1]


def _required_assets(env: dict, outputs: str) -> list[str]:
    return [line.strip() for line in env["REQUIRED"].replace(outputs, "META.").splitlines() if line]


def test_the_attach_workflow_is_both_called_and_dispatchable():
    """Maintainer 2026-12-17: "Never ever build local and transfer to GitHub." 518's tag holds a
    build-dmg.yml whose publish_from_run attaches nothing, so the attach job is its own workflow,
    dispatched on main for such a release with the version, its build run and publish (REQ-1989)."""
    triggers = _attach_workflow()[True]  # PyYAML reads the "on" key as True
    assert set(triggers) == {"workflow_call", "workflow_dispatch"}
    for trigger in ("workflow_call", "workflow_dispatch"):
        inputs = triggers[trigger]["inputs"]
        assert set(inputs) == {"version", "run_id", "publish"}, trigger
        assert inputs["version"]["type"] == "string" and inputs["version"]["required"] is True
        assert inputs["run_id"]["type"] == "string" and inputs["run_id"]["required"] is True
        assert inputs["publish"]["type"] == "boolean" and inputs["publish"]["default"] is False
        assert "required" not in inputs["publish"] or inputs["publish"]["required"] is False
    job = _attach_job()
    assert job["permissions"] == {"contents": "write", "actions": "read"}
    assert _attach_step()["env"]["RUNS"] == "${{ inputs.run_id }}"
    # The publish job's image pushes need the GHCR token, passed by the caller.
    assert triggers["workflow_call"]["secrets"] == {"GHCR": {"required": True}}


def test_the_attach_workflow_publishes_only_through_release_publish():
    """publish true, once the attach job proved the draft complete, calls release-publish.yml,
    which pushes the engine and zaychik images and only then undrafts the release by its channel
    rule. 518 was undrafted by the attach workflow's own step, which pushed no image, and the
    cloud shard pinned to v0.1.0-alpha.518's engine image hit ImagePullBackOff (REQ-1989)."""
    attach = _attach_job()
    assert not any("CHANNEL" in s.get("env", {}) for s in attach["steps"])
    assert _attach_step() == attach["steps"][-1]
    publish = _attach_workflow()["jobs"]["publish"]
    assert publish["needs"] == ["attach"]
    assert publish["if"] == "inputs.publish"
    assert publish["uses"] == f"./.github/workflows/{_RELEASE_PUBLISH_WORKFLOW}"
    assert publish["with"] == {"version": "${{ inputs.version }}", "publish": True}
    assert publish["secrets"] == {"GHCR": "${{ secrets.GHCR }}"}
    assert publish["permissions"] == {"contents": "write", "packages": "write"}
    assert _undraft_step()["if"] == "inputs.publish"
    assert _undraft_step()["env"]["TAG"] == "${{ inputs.version }}"
    assert _undraft_step()["env"]["CHANNEL"] == "${{ needs.metadata.outputs.channel }}"


#: The images a published release's version must have in the registry: the cloud node pins
#: PROVISA_ENGINE_IMAGE and PROVISA_ZAYCHIK_IMAGE to the release tag (scripts/cloud-node-lib.sh).
_RELEASE_VERSION_IMAGES = ("provisa-trino-engine", "provisa-zaychik")
_UNDRAFTS = re.compile(r"--draft=false|--latest(?!=false)|make_latest|draft: false")


def _transitive_needs(jobs: dict, job: str) -> set[str]:
    seen: set[str] = set()
    todo = [job]
    while todo:
        needs = jobs[todo.pop()].get("needs", [])
        for need in [needs] if isinstance(needs, str) else needs:
            if need not in seen:
                seen.add(need)
                todo.append(need)
    return seen


def _pushes_release_image(step: dict, image: str) -> bool:
    """Whether a step pushes ``image`` under the release's version: a build-push-action step, or a
    `docker push` of an image an earlier step of its job tagged."""
    ref = f"ghcr.io/simpleishard-llc/{image}"
    if "uses" in step:
        return (
            step["uses"].startswith("docker/build-push-action@")
            and step["with"]["tags"] == f"{ref}:${{{{ inputs.version }}}}"
        )
    return (
        step["run"].strip() == f'docker push "{ref}:$TAG"'
        and step["env"]["TAG"] == "${{ inputs.version }}"
    )


def test_no_path_publishes_a_release_without_its_engine_and_zaychik_images():
    """Every step of any workflow that undrafts a release or marks it latest runs only after a job
    of its own workflow has pushed (or found already pushed) the engine and zaychik images of that
    very version. 518 (run 50188087405) was published by release-attach-from-run.yml, which built
    no engine image, and the cloud shard pinned to its tag hit ImagePullBackOff (REQ-1989)."""
    undrafting: list[tuple[str, str]] = []
    for path in sorted(_RELEASE_WORKFLOWS.glob("*.yml")):
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        for name, job in jobs.items():
            for step in job.get("steps") or []:
                if not _UNDRAFTS.search(f"{step.get('run', '')}\n{step.get('with', '')}"):
                    continue
                undrafting.append((path.name, name))
                before = _transitive_needs(jobs, name)
                for image in _RELEASE_VERSION_IMAGES:
                    pushers = [
                        need
                        for need in before
                        if any(
                            _pushes_release_image(s, image) for s in jobs[need].get("steps") or []
                        )
                    ]
                    assert pushers, f"{path.name}:{name} publishes without the {image} image"
                    # Never skipped while the undraft runs: same condition or none.
                    for pusher in pushers:
                        assert jobs[pusher].get("if", step.get("if")) == step.get("if"), pusher
    # The one undraft: every other publishing path calls it.
    assert undrafting == [(_RELEASE_PUBLISH_WORKFLOW, "publish-release")], undrafting


def test_the_engine_image_reads_the_plugins_tarball_from_the_draft():
    """The engine image is pushed before the undraft, so its Dockerfile cannot curl the plugins
    tarball from the public download URL, which serves no draft's assets: the job downloads it from
    the draft inside the runner and hands it in as the named build context ``plugins``."""
    jobs = yaml.safe_load((_RELEASE_WORKFLOWS / _RELEASE_PUBLISH_WORKFLOW).read_text())["jobs"]
    steps = jobs["publish-engine-image"]["steps"]
    [fetch] = [s for s in steps if "gh release download" in str(s.get("run", ""))]
    assert fetch["env"]["PLUGINS"] == "${{ needs.metadata.outputs.plugins_name }}"
    assert '-D "$RUNNER_TEMP/plugins"' in fetch["run"]
    [build] = [s for s in steps if "build-push-action" in str(s.get("uses", ""))]
    assert steps.index(fetch) < steps.index(build)
    assert build["with"]["build-contexts"].strip() == "plugins=${{ runner.temp }}/plugins"
    assert jobs["publish-engine-image"]["permissions"]["contents"] == "write"
    dockerfile = (REPO / "docker" / "trino-engine.Dockerfile").read_text()
    assert "COPY --from=plugins provisa-trino-plugins-${PROVISA_VERSION}.tar.gz" in dockerfile
    assert "releases/download/${PROVISA_VERSION}" not in dockerfile


def test_a_publish_from_run_release_attaches_the_earlier_runs_assets_before_anything_leaves():
    """518 (run 50188087405): publish_from_run skipped every build leg, each leg is what attaches
    its assets to the draft, so no draft existed and the undraft failed with "release not found"
    after PyPI and the images had gone out. The attach job creates the draft and attaches the
    earlier runs' assets, then checks the draft holds every asset the undraft requires; every
    publication needs it, and it needs the full set green (REQ-1989, amended 2026-12-17)."""
    workflow = yaml.safe_load(_RELEASE.read_text())
    jobs = workflow["jobs"]
    caller = jobs[_RELEASE_ATTACH]
    # After the extension packages' files are on the draft (attach-extensions), which its check
    # counts (REQ-1989: a bumped pg-ext version never goes out with the previous release's wheels).
    assert caller["if"] == (
        _RELEASE_PUBLISH_JOB
        + " && inputs.publish_from_run != ''"
        + _RELEASE_GATE_GREEN
        + _RELEASE_SOURCE_GREEN
        + f" && needs.{_RELEASE_EXTENSIONS}.result == 'success'"
        + " }}"
    )
    assert set(caller["needs"]) == {_RELEASE_FULL_SET, _RELEASE_SOURCE, _RELEASE_EXTENSIONS}
    assert caller["permissions"] == {"contents": "write", "actions": "read", "packages": "write"}
    assert caller["secrets"] == {"GHCR": "${{ secrets.GHCR }}"}
    assert caller["uses"] == "./.github/workflows/release-attach-from-run.yml"
    # The orchestrator undrafts later (release-publish.yml), after PyPI and the images.
    assert set(caller["with"]) == {"version", "run_id", "publish"}
    assert caller["with"]["version"] == "${{ inputs.version }}"
    assert caller["with"]["publish"] is False
    runs = dict(
        line.strip().split("=", 1) for line in caller["with"]["run_id"].splitlines() if line.strip()
    )
    assert runs == {
        "prebuilt": f"${{{{ needs.{_RELEASE_SOURCE}.outputs.installed }}}}",
        **{
            leg: f"${{{{ needs.{_RELEASE_SOURCE}.outputs.{leg} }}}}"
            for leg in _RELEASE_ATTACHED_LEGS
        },
    }
    job = _attach_job()
    uses = [s.get("uses") for s in job["steps"] if s.get("uses")]
    assert uses == [
        "actions/checkout@v4",
        "./.github/actions/release-metadata",
        "./.github/actions/ensure-release",
    ]
    [meta] = [s for s in job["steps"] if s.get("uses") == "./.github/actions/release-metadata"]
    assert meta["id"] == "meta" and meta["with"] == {"version": "${{ inputs.version }}"}
    [draft] = [s for s in job["steps"] if s.get("uses") == "./.github/actions/ensure-release"]
    assert draft["with"] == {"tag": "${{ inputs.version }}"}
    step = _attach_step()
    env = step["env"]
    assert env["TAG"] == "${{ inputs.version }}" and env["GH_TOKEN"] == "${{ github.token }}"
    artifacts: dict[str, set[str]] = {}
    for line in env["ARTIFACTS"].splitlines():
        if line.strip():
            leg, pattern = line.split()
            artifacts.setdefault(leg, set()).add(pattern)
    assert artifacts == _RELEASE_ATTACH_ARTIFACTS
    # The very list the undraft checks (release-publish.yml), so the draft is proved complete
    # before any upload to PyPI or any image push.
    publish = yaml.safe_load((REPO / ".github/workflows/release-publish.yml").read_text())
    undraft = next(
        s for s in publish["jobs"]["publish-release"]["steps"] if "REQUIRED" in s.get("env", {})
    )
    assert _required_assets(env, "steps.meta.outputs.") == _required_assets(
        undraft["env"], "needs.metadata.outputs."
    )
    for publication in (*_RELEASE_PYPI, *_RELEASE_IMAGE_PUSHES, "publish"):
        assert _RELEASE_ATTACH in jobs[publication]["needs"], publication
    for publication in (*_RELEASE_PYPI, *_RELEASE_IMAGE_PUSHES):
        assert _RELEASE_ATTACHED in jobs[publication]["if"], publication


def test_each_artifact_the_attach_job_takes_is_one_its_leg_uploads():
    """Every artifact pattern names an artifact the leg (or a workflow it calls) uploads on a dry
    run, so a renamed artifact fails here, not on a release."""
    legs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    for leg, patterns in _RELEASE_ATTACH_ARTIFACTS.items():
        files = [legs[leg]["uses"].rsplit("/", 1)[-1]]
        text = (_RELEASE_WORKFLOWS / files[0]).read_text()
        files += re.findall(r"uses: \./\.github/workflows/([\w.-]+)", text)
        names = []
        for name in files:
            for job in yaml.safe_load((_RELEASE_WORKFLOWS / name).read_text())["jobs"].values():
                for s in job.get("steps") or []:
                    if str(s.get("uses", "")).startswith("actions/upload-artifact@"):
                        names.append(re.sub(r"\$\{\{[^}]*\}\}", "*", s["with"]["name"]))
        for pattern in patterns:
            assert any(
                fnmatch.fnmatchcase(pattern, n) or fnmatch.fnmatchcase(n, pattern) for n in names
            ), (leg, pattern, names)


def _fake_gh(tmp: Path) -> Path:
    """A ``gh`` serving runs' artifacts from ``tmp/runs/<id>/<artifact>/`` (``.expired`` marks one
    expired), a draft whose assets are the lines of ``tmp/assets``, and published releases, newest
    first, as the folders ``tmp/releases/<n>-<tag>/`` holding their assets."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, shutil, sys\n"
        f"root = pathlib.Path({str(tmp)!r})\n"
        "a = sys.argv[1:]\n"
        "assets = root / 'assets'\n"
        "log = root / 'log'\n"
        "with log.open('a') as f:\n"
        "    f.write(' '.join(a) + '\\n')\n"
        "releases = root / 'releases'\n"
        "published = sorted(releases.iterdir()) if releases.is_dir() else []\n"
        "tags = {d.name.split('-', 1)[1]: d for d in published}\n"
        "if a[:2] == ['api', '--paginate']:\n"
        "    run = a[2].split('/')[-2]\n"
        "    for d in sorted((root / 'runs' / run).iterdir()):\n"
        "        print(d.name, 'true' if (d / '.expired').exists() else 'false')\n"
        "elif a[:2] == ['run', 'download']:\n"
        "    src = root / 'runs' / a[2] / a[a.index('-n') + 1]\n"
        "    shutil.copytree(src, a[a.index('-D') + 1])\n"
        "elif a[:2] == ['release', 'list']:\n"
        "    assert '--exclude-drafts' in a, a\n"
        "    for d in published:\n"
        "        print(d.name.split('-', 1)[1])\n"
        "elif a[:2] == ['release', 'view'] and a[2] in tags:\n"
        "    for f in sorted(tags[a[2]].iterdir()):\n"
        "        print(f.name)\n"
        "elif a[:2] == ['release', 'download']:\n"
        "    out = pathlib.Path(a[a.index('-D') + 1])\n"
        "    out.mkdir(parents=True, exist_ok=True)\n"
        "    shutil.copy(tags[a[2]] / a[a.index('-p') + 1], out)\n"
        "elif a[:2] == ['release', 'view']:\n"
        "    print(assets.read_text(), end='')\n"
        "elif a[:2] == ['release', 'upload']:\n"
        "    with assets.open('a') as f:\n"
        "        f.write(pathlib.Path(a[3]).name + '\\n')\n"
        "elif a[:2] == ['release', 'edit']:\n"
        "    pass\n"
        "else:\n"
        "    sys.exit('unexpected gh ' + ' '.join(a))\n"
    )
    gh.chmod(0o755)
    return bin_dir


def _run_attach(
    tmp: Path,
    required: list[str],
    runs: dict[str, str] | str,
    artifacts: str,
    pg_ext_version: str = "0.3.0",
):
    step = _attach_step()
    if isinstance(runs, dict):
        runs = "\n".join(f"{leg}={run}" for leg, run in runs.items())
    bin_dir = _fake_gh(tmp)
    (tmp / "temp").mkdir()
    return subprocess.run(  # nosec B603 B607 - the step's own script, a fixed bash argv
        ["bash", "-e", "-c", step["run"]],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp / "temp"),
            "GH_REPO": "o/r",
            "TAG": "v9.9.9-alpha.1",
            "RUNS": runs,
            "ARTIFACTS": artifacts,
            "REQUIRED": "\n".join(required),
            "PG_EXT_VERSION": pg_ext_version,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def _artifact(tmp: Path, run: str, name: str, *files: str, expired: bool = False) -> None:
    folder = tmp / "runs" / run / name
    folder.mkdir(parents=True)
    for file in files:
        (folder / file).write_text(file)
    if expired:
        (folder / ".expired").write_text("")


def test_the_attach_step_attaches_each_legs_required_files_from_its_run(tmp_path):
    (tmp_path / "assets").write_text("Already.dmg\n")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _artifact(tmp_path, "22", "linux-dist", "Q-linux.AppImage")
    _artifact(tmp_path, "22", "provisa-wheel-x86-dist", "provisa-1-x86.whl", "provisa-1.tar.gz")
    _artifact(tmp_path, "22", "provisa-wheel-x86-dist-sha256", "SHA256SUMS")
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "provisa-1-*.whl", "Already.dmg"],
        {"linux": "11", "packages": "22"},
        "linux linux-dist\npackages provisa-wheel-*-dist\n",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # The linux leg's run only; only what the undraft requires; nothing attached twice.
    assert (tmp_path / "assets").read_text().splitlines() == [
        "Already.dmg",
        "P-linux.AppImage",
        "provisa-1-x86.whl",
    ]
    log = (tmp_path / "log").read_text()
    assert "run download 22 -n provisa-wheel-x86-dist-sha256" not in log
    assert "run download 22 -n linux-dist" not in log


def test_the_attach_step_fails_when_the_draft_lacks_a_required_asset(tmp_path):
    (tmp_path / "assets").write_text("")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _artifact(tmp_path, "11", "jdbc-jar", "j.jar", expired=True)
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "j.jar"],
        {"linux": "11", "packages": "11"},
        "linux linux-dist\npackages jdbc-jar\n",
    )
    assert result.returncode != 0
    assert "::error::artifact jdbc-jar of run 11 (packages) has expired" in result.stdout
    assert "lacks j.jar" in result.stdout


def test_the_attach_step_takes_every_legs_artifacts_from_one_run_id_alone(tmp_path):
    """Dispatched by hand (518): run_id is one build run, and every leg's artifacts come from it."""
    (tmp_path / "assets").write_text("")
    _artifact(tmp_path, "50121581570", "linux-dist", "P-linux.AppImage")
    _artifact(tmp_path, "50121581570", "jdbc-jar", "j.jar")
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "j.jar"],
        " 50121581570\n",
        "linux linux-dist\npackages jdbc-jar\n",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "assets").read_text().splitlines() == ["P-linux.AppImage", "j.jar"]


@pytest.mark.parametrize(
    ("channel", "edit"),
    [
        ("alpha", "release edit v9.9.9-alpha.1 --draft=false --prerelease=false --latest"),
        ("stable", "release edit v9.9.9-alpha.1 --draft=false --prerelease=false --latest"),
        ("rc", "release edit v9.9.9-alpha.1 --draft=false --prerelease --latest=false"),
    ],
)
def test_the_undraft_step_marks_the_release_by_its_channel(tmp_path, channel, edit):
    bin_dir = _fake_gh(tmp_path)
    (tmp_path / "assets").write_text("")
    result = subprocess.run(  # nosec B603 B607 - the step's own script, a fixed bash argv
        ["bash", "-e", "-c", _undraft_step()["run"]],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GH_REPO": "o/r",
            "TAG": "v9.9.9-alpha.1",
            "CHANNEL": channel,
            "REQUIRED": "",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    log = (tmp_path / "log").read_text().splitlines()
    assert log == ["release view v9.9.9-alpha.1 --json assets --jq .assets[].name", edit]


def _published(tmp: Path, order: int, tag: str, *files: str) -> None:
    folder = tmp / "releases" / f"{order}-{tag}"
    folder.mkdir(parents=True)
    for file in files:
        (folder / file).write_text(f"{tag} {file}")


def test_the_attach_step_carries_an_unchanged_required_file_from_the_newest_published_release(
    tmp_path,
):
    """REQ-1989 (amended 2026-12-17: never rebuild unchanged code). 518 requires the pg-ext wheels,
    which build-pg-extensions.yml builds, not the build run; pg-ext is unchanged since 517 (0.3.0).
    A required file the run did not attach is copied, inside the runner, from the newest published
    release holding a file of that name: these packages carry their own version in the name, so
    the same name is the same build."""
    (tmp_path / "assets").write_text("")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _published(
        tmp_path, 1, "v0.1.0-alpha.517", "provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl"
    )
    _published(
        tmp_path,
        2,
        "v0.1.0-alpha.516",
        "provisa_pg_ext-0.2.0-py3-none-macosx_15_0_arm64.whl",
        "P-linux.AppImage",
    )
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "provisa_pg_ext-*-py3-none-macosx_15_0_arm64.whl"],
        "11",
        "linux linux-dist\n",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "assets").read_text().splitlines() == [
        "P-linux.AppImage",
        "provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl",
    ]
    log = (tmp_path / "log").read_text().splitlines()
    downloads = [line for line in log if line.startswith("release download")]
    assert len(downloads) == 1, downloads
    assert downloads[0].startswith(
        "release download v0.1.0-alpha.517 -p provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl"
    )
    assert any(
        line.startswith("release upload v9.9.9-alpha.1 ")
        and line.endswith("/provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl")
        for line in log
    ), log
    assert "carried provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl from v0.1.0-alpha.517" in (
        result.stdout
    )


def test_the_attach_step_carries_nothing_when_the_run_attached_every_required_file(tmp_path):
    (tmp_path / "assets").write_text("")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _published(tmp_path, 1, "v0.1.0-alpha.517", "P-linux.AppImage")
    result = _run_attach(tmp_path, ["P-linux.AppImage"], "11", "linux linux-dist\n")
    assert result.returncode == 0, result.stdout + result.stderr
    log = (tmp_path / "log").read_text()
    assert "release list" not in log and "release download" not in log


def test_the_attach_step_fails_when_no_published_release_holds_the_missing_file(tmp_path):
    (tmp_path / "assets").write_text("")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _published(tmp_path, 1, "v0.1.0-alpha.517", "provisa_pg_ext-0.3.0-py3-none-win_amd64.whl")
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "provisa_pg_ext-*-py3-none-macosx_15_0_arm64.whl"],
        "11",
        "linux linux-dist\n",
    )
    assert result.returncode != 0
    # Named at the tag's pg-ext version, the only one it takes (REQ-1989).
    assert "lacks provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl" in result.stdout
    assert "release download" not in (tmp_path / "log").read_text()


def test_the_attach_step_fails_on_a_leg_with_no_run(tmp_path):
    (tmp_path / "assets").write_text("")
    result = _run_attach(tmp_path, ["x"], {"linux": ""}, "linux linux-dist\n")
    assert result.returncode != 0
    assert "named no run for the linux leg" in result.stdout


def test_every_job_that_leaves_a_release_run_needs_the_full_set_gate():
    """REQ-1989 (amended 2026-12-17): every job of the release that publishes anything needs the
    gate to pass first. 518 (run 50158666820): the demo image was pushed though the full set was
    red. Legs attach only to the draft, which nobody sees until the undraft."""
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]

    def steps_of(body: dict) -> list[dict]:
        """A job's steps, or those of the attach workflow it calls (a leg attaches only)."""
        if body.get("uses") == "./.github/workflows/release-attach-from-run.yml":
            return [
                s for job in _attach_workflow()["jobs"].values() for s in job.get("steps") or []
            ]
        return body.get("steps") or []

    leaving = {
        job
        for job, body in jobs.items()
        if any(
            _LEAVES_THE_RUN.search(f"{s.get('uses', '')}\n{s.get('run', '')}")
            for s in steps_of(body)
        )
    } | {"publish"}
    assert leaving >= {
        *_RELEASE_PYPI,
        *_RELEASE_IMAGE_PUSHES,
        _RELEASE_ATTACH,
        _RELEASE_RECORDS,
        "publish",
    }
    for job in sorted(leaving):
        assert _RELEASE_FULL_SET in jobs[job]["needs"], job
        assert f"needs.{_RELEASE_FULL_SET}.result == 'success'" in jobs[job]["if"], job


def test_a_run_building_some_legs_publishes_nothing_beyond_their_attachments():
    """A run given legs builds and attaches those legs and nothing else leaves it: publish-source
    is skipped there, so every publish job (each needs it green) and the undraft are; the full-set
    gate, which only publications need, is skipped too. The release publishes with
    publish_from_run naming the runs it takes the legs from."""
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    whole = f"needs.{_RELEASE_VERSION_CHECK}.outputs.partial != 'true'"
    assert jobs[_RELEASE_SOURCE]["if"] == f"${{{{ {whole} }}}}"
    assert jobs[_RELEASE_FULL_SET]["if"].endswith(f" && {whole} }}}}")
    for job in (*_RELEASE_PYPI, *_RELEASE_IMAGE_PUSHES, "publish"):
        assert f"needs.{_RELEASE_SOURCE}.result == 'success'" in jobs[job]["if"], job
        assert _RELEASE_SOURCE in jobs[job]["needs"], job


def test_leg_inputs_finds_each_leg_not_built_here_on_this_commit():
    """leg-inputs runs scripts/ci/publish_from_run.py inputs on the checked legs of this commit,
    reading other runs of this workflow (actions: read) and nothing else."""
    job = yaml.safe_load(_RELEASE.read_text())["jobs"][_RELEASE_LEG_INPUTS]
    assert job["needs"] == _RELEASE_VERSION_CHECK
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert job["outputs"] == {
        name: f"${{{{ steps.find.outputs.{name} }}}}"
        for name in ("prebuilt_run", "python_runtime_run", "install_run")
    }
    [find] = [s for s in job["steps"] if s.get("id") == "find"]
    run = " ".join(find["run"].split())
    assert run == (
        'python3 scripts/ci/publish_from_run.py inputs --legs "$LEGS" --version "$VERSION" '
        '--repo "$GITHUB_REPOSITORY" --sha "$GITHUB_SHA" >> "$GITHUB_OUTPUT"'
    )
    assert find["env"]["LEGS"] == f"${{{{ needs.{_RELEASE_VERSION_CHECK}.outputs.legs }}}}"
    assert not _LEAVES_THE_RUN.search(run)


#: The artifacts each leg reads of a leg it needs, by that leg.
_RELEASE_READ_ARTIFACTS = {
    "prebuilt": {"docker-images-obs", "docker-images-demo", "trino-plugins", "provisa-ui-dist"},
    "python-runtime": {"provisa-python-runtime-wheels"},
}


def test_a_leg_reads_a_leg_not_built_in_its_run_from_the_run_it_is_given():
    """Every download in macOS, Windows and Linux of an artifact another leg builds takes the run
    its input names (empty: this run's, with no token), and every job of those legs that sets its
    own permissions reads actions."""
    legs = _release_legs()
    for job in ("macos", "windows", "linux"):
        name, leg = legs[job]
        declared = leg[True]["workflow_call"]["inputs"]
        reads = _RELEASE_LEG_READS[job]
        seen = set()
        for inner, body in leg["jobs"].items():
            downloads = [
                s for s in body.get("steps") or [] if "download-artifact" in str(s.get("uses"))
            ]
            for step in downloads:
                artifact = step["with"]["name"]
                [source] = [r for r in reads if artifact in _RELEASE_READ_ARTIFACTS[r]]
                var = f"{source.replace('-', '_')}_run"
                assert declared[var]["default"] == "" and not declared[var]["required"], name
                assert step["with"]["run-id"] == f"${{{{ inputs.{var} || github.run_id }}}}"
                assert step["with"]["github-token"] == (
                    f"${{{{ inputs.{var} != '' && github.token || '' }}}}"
                )
                seen.add(source)
            if downloads and "permissions" in body:
                assert body["permissions"].get("actions") == "read", (name, inner)
        assert seen == set(reads), name
    orchestrator = yaml.safe_load(_RELEASE.read_text())["jobs"]
    for job in ("macos", "windows", "linux"):
        assert orchestrator[job]["permissions"] == {"contents": "write", "actions": "read"}, job


def test_every_step_of_the_release_that_leaves_the_run_waits_for_publish():
    """A dry run builds every artifact and publishes nothing: each step that creates or changes
    the release, uploads to PyPI, signs an attestation or logs in to push an image carries
    `if: inputs.publish` (or its whole job does), and an image build pushes only on publish."""
    seen = 0
    for _job, (name, leg) in _release_legs().items():
        for job, body in leg["jobs"].items():
            job_gated = body.get("if") == "inputs.publish"
            for step in body.get("steps") or []:
                where = f"{name}:{job}:{step.get('name')}"
                text = f"{step.get('uses') or ''}\n{step.get('run') or ''}"
                if _LEAVES_THE_RUN.search(text):
                    seen += 1
                    # An image push may also wait for the published-tag check, as below.
                    condition = str(step.get("if"))
                    assert (
                        job_gated
                        or condition == "inputs.publish"
                        or condition.startswith("inputs.publish && ")
                    ), where
                push = (step.get("with") or {}).get("push")
                if push is not None:
                    seen += 1
                    # A push may also wait for the published-tag check (a version already
                    # published is never pushed over), but never on less than inputs.publish.
                    assert (
                        job_gated
                        or push == "${{ inputs.publish }}"
                        or push.startswith("${{ inputs.publish && ")
                    ), where
    # PyPI's uploads are the orchestrator's own jobs, gated as a whole by the publish expression.
    # So is the demo image's push (REQ-2006).
    for job, body in yaml.safe_load(_RELEASE.read_text())["jobs"].items():
        if job in _RELEASE_PYPI:
            assert body["if"].startswith(_RELEASE_PUBLISH_JOB + " && "), job
            seen += sum("pypi-publish" in str(s.get("uses", "")) for s in body["steps"])
        if job in _RELEASE_IMAGE_PUSHES:
            assert body["if"] == (
                _RELEASE_PUBLISH_JOB + _RELEASE_GATE_GREEN + _RELEASE_IMAGE_PUSH_END
            ), job
        if job == _RELEASE_RECORDS:
            assert body["if"].startswith(_RELEASE_PUBLISH_JOB + _RELEASE_GATE_GREEN), job
        if job in _RELEASE_IMAGE_PUSHES:
            seen += sum(bool(_LEAVES_THE_RUN.search(str(s.get("run", "")))) for s in body["steps"])
    assert seen >= 16, f"only {seen} publishing steps found: the pattern no longer matches them"


def test_no_leg_of_the_release_reads_the_pushed_ref():
    """A leg is built for the `version` it is given -- the same on a tag, and the only version
    there is on a dry run, where the ref is a branch."""
    for _job, (name, _leg) in _release_legs().items():
        text = (REPO / ".github" / "workflows" / name).read_text()
        assert "github.ref_name" not in text and "GITHUB_REF_NAME" not in text, name
        assert "github.ref " not in text and "github.ref}" not in text, name
    metadata = (REPO / ".github" / "actions" / "release-metadata" / "action.yml").read_text()
    assert "GITHUB_REF" not in metadata and "github.ref" not in metadata


def test_every_asset_name_a_leg_uses_is_one_the_metadata_action_resolves():
    action = yaml.safe_load(
        (REPO / ".github" / "actions" / "release-metadata" / "action.yml").read_text()
    )
    resolved = set(action["outputs"])
    for _job, (name, leg) in _release_legs().items():
        text = (REPO / ".github" / "workflows" / name).read_text()
        used = set(re.findall(r"needs\.metadata\.outputs\.(\w+)", text))
        if not used:
            continue
        declared = leg["jobs"]["metadata"]["outputs"]
        assert used <= set(declared) <= resolved, name
        for output, value in declared.items():
            assert value == f"${{{{ steps.meta.outputs.{output} }}}}"
        step = leg["jobs"]["metadata"]["steps"][-1]
        assert step["uses"] == "./.github/actions/release-metadata"
        assert step["with"] == {"version": "${{ inputs.version }}"}


_INPUT_REF = re.compile(r"\$\{\{\s*inputs\.([\w-]+)\s*\}\}")
_INPUT_TEST = re.compile(r"^\(?\s*inputs\.([\w-]+)\s*(==|!=)\s*'([^']*)'\s*\)?$")


def _effective_steps(steps: list[dict]) -> list[dict]:
    """A job's steps with each local composite action (`uses: ./.github/actions/<name>`) replaced
    by the steps of its action.yml that its inputs let run. A conjunct of a step's `if` that tests
    an input against a literal is decided from the caller's `with:` (an input it does not pass
    takes the action's default, and GitHub gives an input with neither the empty string); any
    other conjunct depends on the run and is taken as possibly true. `${{ inputs.<name> }}` in a
    step's `with:` is replaced the same way, so an artifact name comes out as the caller sees it."""
    out: list[dict] = []
    for step in steps:
        uses = step.get("uses") or ""
        if not uses.startswith("./.github/actions/"):
            out.append(step)
            continue
        action = yaml.safe_load((REPO / uses / "action.yml").read_text())
        if action["runs"]["using"] != "composite":
            out.append(step)
            continue
        declared = action.get("inputs") or {}
        given = step.get("with") or {}
        for name in given:
            assert name in declared, f"{uses} takes no input {name!r}"
        # GitHub's own rule: an input neither passed nor defaulted reads as ''.
        values = {
            name: str(given.get(name, spec.get("default", ""))) for name, spec in declared.items()
        }

        def runs(condition: object) -> bool:
            for conjunct in str(condition).split("&&"):
                test = _INPUT_TEST.match(conjunct.strip())
                if test is None:
                    continue
                name, op, literal = test.groups()
                assert name in values, f"{uses} tests undeclared input {name!r}"
                if (values[name] == literal) != (op == "=="):
                    return False
            return True

        inner = []
        for sub in action["runs"]["steps"]:
            if "if" in sub and not runs(sub["if"]):
                continue
            with_ = {
                key: _INPUT_REF.sub(lambda m: values[m.group(1)], val)
                if isinstance(val, str)
                else val
                for key, val in (sub.get("with") or {}).items()
            }
            inner.append({**sub, "with": with_})
        out.extend(_effective_steps(inner))
    return out


def test_composite_action_steps_follow_the_callers_inputs():
    """The trino-plugins action uploads its artifact only in the prime phase and downloads it only
    in the restore phase, under the name the caller's key-prefix gives it."""
    step = {"uses": "./.github/actions/trino-plugins"}

    def artifacts(inputs: dict, kind: str) -> list[str]:
        return [
            s["with"]["name"]
            for s in _effective_steps([{**step, "with": inputs}])
            if kind in (s.get("uses") or "")
        ]

    assert artifacts({"phase": "prime"}, "upload-artifact") == ["trino-plugins"]
    assert artifacts({"phase": "prime"}, "download-artifact") == []
    assert artifacts({"phase": "restore"}, "upload-artifact") == []
    assert artifacts({"phase": "restore"}, "download-artifact") == ["trino-plugins"]
    assert artifacts({"phase": "prime", "key-prefix": "x-"}, "upload-artifact") == [
        "x-trino-plugins"
    ]


# The artifact each caching action's `phase: prime` uploads, under the caller's key-prefix.
_PRIMED_ARTIFACT = {
    "./.github/actions/trino-plugins": "trino-plugins",
    "./.github/actions/zaychik-image": "zaychik-image",
    "./.github/actions/duckdb-ext-wheels": "duckdb-ext-wheels",
    "./.github/actions/maven-jars": "maven-jars",
    "./.github/actions/rust-toolchain": "rust-toolchain",
}


def _primed_upload(step: dict) -> str | None:
    """The artifact a caching action step uploads: its prime phase uploads the run's artifact
    under the caller's key-prefix; any other step of it uploads none."""
    given = step.get("with") or {}
    if step.get("uses") not in _PRIMED_ARTIFACT or given.get("phase") != "prime":
        return None
    return given.get("key-prefix", "") + _PRIMED_ARTIFACT[step["uses"]]


def test_a_leg_that_reads_another_legs_artifact_starts_after_it():
    """Artifacts are the run's: a leg downloads what another leg uploaded, so the orchestrator
    must order them. Every named download in a leg is uploaded in that leg or in one it needs. A
    step that uses a local composite action uploads and downloads what that action's steps do for
    the inputs it passes, and a job that calls a local workflow what that workflow's jobs do (the
    dry run's duckdb-extensions job uploads the wheels its image builds read)."""
    orchestrator = yaml.safe_load(_RELEASE.read_text())["jobs"]

    def per_matrix_entry(body: dict) -> list[dict]:
        entries = ((body.get("strategy") or {}).get("matrix") or {}).get("include") or [{}]

        def named(step: dict, entry: dict) -> dict:
            with_ = dict(step.get("with") or {})
            if isinstance(with_.get("name"), str):
                for key, value in entry.items():
                    with_["name"] = with_["name"].replace(f"${{{{ matrix.{key} }}}}", str(value))
            return {**step, "with": with_}

        return [
            {**body, "steps": [named(st, entry) for st in body.get("steps") or []]}
            for entry in entries
        ]

    def expanded(body: dict) -> list[dict]:
        called = str(body.get("uses") or "")
        if not called.startswith("./.github/workflows/"):
            return [body]
        inner = yaml.safe_load((REPO / called).read_text())["jobs"].values()
        return [b for job in inner for m in per_matrix_entry(job) for b in expanded(m)]

    def needed(job: str) -> set[str]:
        direct = orchestrator[job].get("needs") or []
        direct = [direct] if isinstance(direct, str) else direct
        return set(direct).union(*(needed(d) for d in direct)) if direct else set()

    uploads: dict[str, set[str]] = {}
    downloads: dict[str, set[str]] = {}
    jobs = {job: [body] for job, body in orchestrator.items() if job in _RELEASE_OWN}
    jobs.update({job: list(leg["jobs"].values()) for job, (_n, leg) in _release_legs().items()})
    for job, bodies in jobs.items():
        for body in (b for top in bodies for b in expanded(top)):
            for step in _effective_steps(body.get("steps") or []):
                artifact = (step.get("with") or {}).get("name")
                if not artifact:
                    continue
                if "upload-artifact" in (step.get("uses") or ""):
                    uploads.setdefault(job, set()).add(artifact)
                if "download-artifact" in (step.get("uses") or ""):
                    downloads.setdefault(job, set()).add(artifact)
    crossed = 0
    for job, wanted in downloads.items():
        for artifact in wanted - uploads.get(job, set()):
            source = [other for other, made in uploads.items() if artifact in made]
            assert len(source) == 1, f"{job} downloads {artifact!r}, uploaded by {source}"
            assert source[0] in needed(job), (
                f"{job} reads {artifact!r} of {source[0]} without needing it"
            )
            crossed += 1
    assert crossed >= 5, crossed


def test_a_leg_is_passed_its_secrets_by_name():
    orchestrator = yaml.safe_load(_RELEASE.read_text())["jobs"]
    for job, (name, leg) in _release_legs().items():
        text = (REPO / ".github" / "workflows" / name).read_text()
        read = set(re.findall(r"secrets\.([A-Z0-9_]+)", text)) - {"GITHUB_TOKEN"}
        declared = set((leg[True]["workflow_call"].get("secrets") or {}))
        assert read == declared, f"{name} reads {read ^ declared} without declaring it"
        assert set(orchestrator[job].get("secrets") or {}) == declared, job


def _sampler_keep(tmp_path, uploader: str, **env: str):
    """sampler-keep.cjs with its minute made 50 ms, run for a second beside a stand-in uploader."""
    script = (REPO / "scripts" / "ci" / "lanes" / "sampler-keep.cjs").read_text()
    minute = "const INTERVAL_MS = 60_000;"
    assert script.count(minute) == 1
    keep = tmp_path / "sampler-keep.cjs"
    keep.write_text(
        script.replace(minute, "const INTERVAL_MS = 5_000;").replace("}, INTERVAL_MS);", "}, 50);")
    )
    dist = tmp_path / "_actions/actions/upload-artifact/v4/dist/upload/index.js"
    dist.parent.mkdir(parents=True)
    dist.write_text(uploader)
    (tmp_path / "provisa").mkdir()
    node = shutil.which("node")
    assert node, "node is on every CI runner and dev machine"
    running = subprocess.Popen(  # noqa: S603 -- the repository's own script
        [node, str(keep), str(tmp_path / "sampler"), "sampler-live-x"],
        env={"PATH": os.environ["PATH"], "RUNNER_WORKSPACE": str(tmp_path / "provisa"), **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        return running.communicate(timeout=2)[0], running.returncode
    except subprocess.TimeoutExpired:
        running.kill()
        return running.communicate()[0], None


_ARTIFACT_TOKEN = {"ACTIONS_RUNTIME_TOKEN": "t", "ACTIONS_RESULTS_URL": "http://results"}


def test_the_samples_leave_the_runner_while_the_lane_runs(tmp_path):
    """Run 52308773230 lost its machine 84 minutes in: no artifact, and no log either, since GitHub
    has a job's log only once the runner uploads it. The samples go up every minute, under two names
    in turn, because an upload deletes the artifact it replaces before it writes."""
    asked = tmp_path / "asked"
    out, code = _sampler_keep(
        tmp_path,
        "const e = process.env;"
        f"require('fs').appendFileSync({json.dumps(str(asked))}, [e.INPUT_NAME, e.INPUT_PATH,"
        " e.INPUT_OVERWRITE, 'GITHUB_OUTPUT' in e].join(' ') + '\\n');",
        GITHUB_OUTPUT="/gone",
        **_ARTIFACT_TOKEN,
    )
    assert code is None, out  # it uploads until killed
    lines = asked.read_text().splitlines()
    assert len(lines) >= 3, out
    for i, line in enumerate(lines):
        assert line == f"sampler-live-x-{i % 2} {tmp_path / 'sampler'} true false"
    assert "sampler-live-x-0: uploaded" in out


def test_an_upload_of_the_samples_that_fails_is_said_and_the_next_one_still_runs(tmp_path):
    out, code = _sampler_keep(
        tmp_path, "console.error('storage refused'); process.exit(3);", **_ARTIFACT_TOKEN
    )
    assert code is None, out
    assert "sampler-live-x-0: NOT uploaded (3)" in out and "storage refused" in out
    assert "sampler-live-x-1: NOT uploaded (3)" in out


def test_the_samples_uploader_refuses_to_start_without_the_artifact_token(tmp_path):
    out, code = _sampler_keep(tmp_path, "")
    assert code == 1 and "no artifact token in the environment" in out


def test_the_lane_starts_the_samples_uploader_from_an_action_before_the_lane_runs():
    """Only an action is given the artifact token, and it is exported to no later step."""
    steps = yaml.safe_load((REPO / ".github/workflows/lane.yml").read_text())["jobs"]
    (job,) = steps.values()
    names = [s.get("name") for s in job["steps"]]
    keep = job["steps"][names.index("Keep the samples off the runner")]
    assert names.index("Sample the runner") < names.index(keep["name"]) < names.index("Prepare")
    assert keep["if"] == "inputs.sampler"
    assert keep["uses"].startswith("actions/github-script@")
    assert "scripts/ci/lanes/sampler-keep.cjs" in keep["with"]["script"]
    assert "exportVariable" not in keep["with"]["script"]
    # The uploader it runs is the one the job's own upload steps bring to the runner.
    assert "actions/upload-artifact@v4" in {s.get("uses") for s in job["steps"]}


def test_the_leaf_check_reads_the_samples_where_the_lane_s_artifact_holds_them():
    """upload-artifact roots an artifact at the closest directory above all its paths, so a second
    path beside the samples' directory moves them one level down (runs 53125569416, 53143587417)."""
    (lane,) = yaml.safe_load((REPO / ".github/workflows/lane.yml").read_text())["jobs"].values()
    steps = {s.get("name"): s for s in lane["steps"]}
    written = re.search(r'sampler\.sh "\$RUNNER_TEMP/(\S+)"', steps["Sample the runner"]["run"])
    assert written
    uploaded = steps["Upload the runner's samples"]["with"]["path"].split("\n")
    paths = [p.replace("${{ runner.temp }}", "/temp") for p in uploaded if p]
    # What the action searches: a directory named whole, or the directory a pattern or file is in.
    roots = [p.rstrip("/") if p.endswith("/") else os.path.dirname(p) for p in paths]
    held = os.path.relpath(f"/temp/{written[1]}", os.path.commonpath(roots))

    check = yaml.safe_load((REPO / ".github/workflows" / _LEAF_CHECK).read_text())["jobs"]
    results = check["lane-results"]["steps"]
    (into,) = [
        s["with"]["path"]
        for s in results
        if s.get("with", {}).get("name") == "sampler-leaf-sampler-1of2"
    ]
    (script,) = [s["run"] for s in results if s.get("name") == "Each lane left what it should"]
    read = re.findall(rf"{re.escape(into)}/\S+", script)
    assert len(read) == 4 and set(read) == {f"{into}/{held}"}


def test_a_sample_names_the_containers_the_swap_and_the_free_disk():
    script = (REPO / "scripts" / "ci" / "lanes" / "sampler.sh").read_text()
    loop = script[script.index("while true; do") :]
    assert "swap:" in loop and "df -m /" in loop and "containers 2>&1" in loop
    assert "timeout 10 docker stats --no-stream" in script


def test_the_sampler_shows_process_names_and_arguments_and_no_credential():
    """The runner's samples are uploaded: a process is shown by name and arguments, never by its
    environment, and an argument that names a password, token, secret or key loses its value."""
    import subprocess

    script = (REPO / "scripts" / "ci" / "lanes" / "sampler.sh").read_text()
    commands = "\n".join(
        line for line in script.splitlines() if line.strip() and not line.lstrip().startswith("#")
    )
    # A process's arguments are read from /proc/<pid>/cmdline, and `ps` is asked for no column
    # beyond pid and memory (no `e` modifier): nothing reads a process's environment.
    (asked,) = re.findall(r"ps (-\S+ \S+)", commands)
    assert asked == "-eo pid=,pmem=,rss="
    assert "/proc/$1/cmdline" in commands
    assert "environ" not in commands and "printenv" not in commands
    redact = re.search(r"sed -E '(s/.*?/Ig)'", script).group(1).removesuffix("Ig") + "g"
    shown = subprocess.run(  # noqa: S603 -- the script's own expression, on made-up lines
        ["perl", "-lpe", redact.replace("[= ]", "[= ]") + "i"],
        input=(
            "redis-server --requirepass hunter2 --port 6379\n"
            "psql --password=abc123 -h db\n"
            "tool --api-key sk-12345 --TOKEN=xyz\n"
            "uvicorn main:app --host 0.0.0.0 --port 3900\n"
        ),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert shown == [
        "redis-server --requirepass <redacted> --port 6379",
        "psql --password=<redacted> -h db",
        "tool --api-key <redacted> --TOKEN=<redacted>",
        "uvicorn main:app --host 0.0.0.0 --port 3900",
    ]


def test_a_test_that_did_not_run_is_named_and_counted_as_not_executed(
    tmp_path, monkeypatch, capsys
):
    """Skipped by its own condition, or never started after an earlier failure in a serial group:
    each is listed by name with its reason, under a count of its own -- never among the passed."""
    import importlib.util
    import json

    spec = importlib.util.spec_from_file_location(
        "playwright_not_executed", REPO / "scripts" / "ci" / "lanes" / "playwright_not_executed.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def test(status, results, reason=None):
        annotations = [{"type": "skip", "description": reason}] if reason else []
        return {"status": status, "results": results, "annotations": annotations}

    report = {
        "suites": [
            {
                "title": "kaggle-source.spec.ts",
                "file": "kaggle-source.spec.ts",
                "specs": [
                    {"title": "passes", "file": "kaggle-source.spec.ts",
                     "tests": [test("expected", [{"status": "passed"}])]},
                    {"title": "fails", "file": "kaggle-source.spec.ts",
                     "tests": [test("unexpected", [{"status": "failed"}, {"status": "failed"}])]},
                ],
                "suites": [
                    {
                        "title": "live Kaggle API",
                        "specs": [
                            {"title": "single-file dataset", "file": "kaggle-source.spec.ts",
                             "tests": [test("skipped", [{"status": "skipped"}],
                                            "KAGGLE_API_TOKEN not set in the environment")]},
                            {"title": "after the failure", "file": "kaggle-source.spec.ts",
                             "tests": [test("skipped", [])]},
                        ],
                    }
                ],
            }
        ]
    }  # fmt: skip
    path = tmp_path / "results.json"
    path.write_text(json.dumps(report))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert module.main(["x", str(path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "NOT EXECUTED: 2 test(s)",
        "- kaggle-source.spec.ts › live Kaggle API › after the failure -- did not run",
        "- kaggle-source.spec.ts › live Kaggle API › single-file dataset -- "
        "KAGGLE_API_TOKEN not set in the environment",
    ]
    assert "### Not executed: 2" in summary.read_text()
    assert "not counted as passed" in summary.read_text()
    # A report that is not there is an error, not an empty list.
    with pytest.raises(FileNotFoundError):
        module.main(["x", str(tmp_path / "absent.json")])


def test_the_core_ui_jobs_report_what_did_not_execute_and_sample_the_runner():
    jobs = yaml.safe_load((REPO / ".github/workflows/ui-e2e-core.yml").read_text())["jobs"]
    for job in ("playwright", "provisioning"):
        given = jobs[job]["with"]
        # The line reporter prints each failure as it fails: a runner stopped early still leaves
        # every failure it reached in the log.
        assert "--reporter=line,html,json" in given["run"]
        # The run stops itself inside the job's bound, so a slow run still leaves its reports: a
        # run killed by the job timeout writes none (release .479's core lane).
        limit = re.search(r"--global-timeout=(\d+)", given["run"])
        assert limit is not None, job
        assert 15 <= int(given["timeout"]) - int(limit.group(1)) / 60000 <= 30, job
        assert "PLAYWRIGHT_JSON_OUTPUT_NAME=playwright-results.json" in given["run"]
        assert given["after"] == "bash ../scripts/ci/lanes/ui-core-after.sh playwright-results.json"
        assert given["prepare"] == "scripts/ci/lanes/ui-core-prepare.sh"
        assert given["sampler"] is True
        assert "provisa-ui/playwright-results.json" in given["artifact-path"]


# --- the leaves' own check ------------------------------------------------------------------------


def _leaf_check() -> tuple[str, dict]:
    path = REPO / ".github" / "workflows" / _LEAF_CHECK
    return path.read_text(), yaml.safe_load(path.read_text())


def test_the_leaf_check_runs_only_on_ci_branches_and_never_on_main_or_a_tag():
    text, workflow = _leaf_check()
    trigger = workflow[True]
    assert set(trigger) == {"push", "workflow_dispatch"}
    assert trigger["push"] == {"branches": ["ci/**"], "paths": [".github/**", "scripts/ci/**"]}
    assert "tags" not in trigger["push"]
    jobs = workflow["jobs"]
    # A manual run started on any other ref does nothing: `scope` runs only on a ci/** branch
    # and every other job needs it, directly or through a job that does.
    assert jobs["scope"]["if"] == "startsWith(github.ref, 'refs/heads/ci/')"

    def reaches_scope(job: str) -> bool:
        needs = jobs[job].get("needs") or []
        needs = [needs] if isinstance(needs, str) else needs
        return "scope" in needs or any(reaches_scope(n) for n in needs)

    for job in jobs:
        assert job == "scope" or reaches_scope(job), f"{job} can run without scope"
    # The one job that runs `always()` says the branch condition itself.
    assert "always()" in jobs["verdict"]["if"]
    assert "startsWith(github.ref, 'refs/heads/ci/')" in jobs["verdict"]["if"]
    assert set(jobs["verdict"]["needs"]) == set(jobs) - {"verdict"}


def _needs(body: dict) -> list[str]:
    needs = body.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def test_the_leaf_check_expects_each_job_as_its_own_condition_allows_on_a_ci_branch():
    """The verdict runs only on a ci/** branch. A job whose condition needs a tag is skipped
    there, and the verdict expects it skipped; every other job it expects to succeed. A job
    downstream of a skipped one runs only with a condition of its own: under GitHub's implicit
    success() a skipped job anywhere upstream skips it (release-results and level-1 were, and
    the verdict failed every push)."""
    text, workflow = _leaf_check()
    jobs = workflow["jobs"]
    on_tag = {
        job for job, body in jobs.items() if "github.ref_type == 'tag'" in str(body.get("if"))
    }
    assert on_tag == {"release-publication"}, on_tag
    verdict = jobs["verdict"]["steps"][0]["run"]
    said = set(re.findall(r'expected\["([\w-]+)"\] = "skipped"', verdict))
    assert said == on_tag, said

    def below(job: str) -> bool:
        return any(n in on_tag or below(n) for n in _needs(jobs[job]))

    for job, body in jobs.items():
        if job == "verdict" or job in on_tag or not below(job):
            continue
        assert "if" in body, f"{job} is downstream of a job skipped on a branch and has no if"


def test_the_leaf_check_reads_no_secret_and_can_publish_nothing():
    for name in (_LEAF_CHECK, "ci-leaf-stub-leg.yml"):
        path = REPO / ".github" / "workflows" / name
        workflow = yaml.safe_load(path.read_text())
        # Its token reads the repository and nothing else, for every job.
        assert workflow["permissions"] == {"contents": "read"}
        for job, body in workflow["jobs"].items():
            read = set(re.findall(r"secrets\.([A-Za-z0-9_]+)", yaml.safe_dump(body)))
            assert not read, f"{name}:{job} reads {sorted(read)}"
            # What the lane's self-test passes as a secret is a made-up literal (to show an
            # expression over the matrix reaches one lane), never a repository secret.
            passed = body.get("secrets") or {}
            assert not [k for k, v in passed.items() if "secrets." in str(v)], f"{name}:{job}"
            assert "permissions" not in body, f"{name}:{job} widens its token"
            # No leg of the release is called, and no step is one that publishes.
            assert not str(body.get("uses", "")).startswith("./.github/workflows/release-")
            for step in body.get("steps") or []:
                step_text = f"{step.get('uses') or ''}\n{step.get('run') or ''}"
                assert not re.search(
                    r"pypi-publish|action-gh-release|gh release (create|upload|edit)|docker push|"
                    r"docker/login-action|attest-build-provenance",
                    step_text,
                ), f"{name}:{job}:{step.get('name')}"
                assert (step.get("with") or {}).get("push") in (None, False)
                # ensure-release, the one action here that could create a release, is skipped.
                if "ensure-release" in str(step.get("uses", "")):
                    assert step["if"] == "${{ fromJSON('false') }}"
    # The proof scaffolding is gone (it was removed when the refactor reached main): no job
    # calls a real caller workflow -- only the lane workflow and the stand-in leg -- and the file
    # that chose a proof level does not exist.
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / _LEAF_CHECK).read_text())["jobs"]
    for job, body in jobs.items():
        if "uses" in body:
            assert body["uses"] in (LANE, "./.github/workflows/ci-leaf-stub-leg.yml"), job
    assert not (REPO / ".github" / "ci-proof-level").exists()


def test_no_workflow_inherits_secrets_or_serialises_them():
    """Every reusable workflow declares the secrets it can be given and is passed them by name.
    None is handed everything (`secrets: inherit`), and none turns the secrets context into
    text."""
    for path in WORKFLOWS:
        text = path.read_text()
        code = "\n".join(
            line.split(" #")[0] for line in text.splitlines() if not line.lstrip().startswith("#")
        )
        assert "secrets: inherit" not in code, path.name
        assert "toJSON(secrets" not in code.replace(" ", ""), path.name
        workflow = yaml.safe_load(text)
        call = (workflow.get(True) or {}).get("workflow_call")
        if call is None and "workflow_call" not in (workflow.get(True) or {}):
            continue
        declared = set((call or {}).get("secrets") or {})
        read = set(re.findall(r"secrets\.([A-Za-z0-9_]+)", code)) - {"GITHUB_TOKEN"}
        assert read <= declared, f"{path.name} reads {sorted(read - declared)} without declaring it"
    # ... and each caller passes only names the workflow it calls declares.
    for workflow, job, body in _jobs():
        target = str(body.get("uses", ""))
        if not target.startswith("./.github/workflows/"):
            continue
        called = yaml.safe_load((REPO / target).read_text())
        declared = set(((called[True] or {}).get("workflow_call") or {}).get("secrets") or {})
        assert set(body.get("secrets") or {}) <= declared, f"{workflow}:{job} -> {target}"


def test_the_leaf_check_covers_every_leaf_or_says_why_not():
    text, workflow = _leaf_check()
    used = {
        str(step["uses"]).rsplit("/", 1)[-1]
        for body in workflow["jobs"].values()
        for step in body.get("steps") or []
        if str(step.get("uses", "")).startswith("./.github/actions/")
    }
    actions = {p.parent.name for p in ACTIONS}
    left_out = {"apple-signing", "nixos-vm", "conformance-instance"}
    assert used == actions - left_out, used ^ (actions - left_out)
    header = text.split("\nname: ", 1)[0]
    for action in left_out:
        assert f"#   - {action}:" in header, f"the header does not say why {action} is left out"
    called = {str(b.get("uses", "")) for b in workflow["jobs"].values()}
    assert LANE in called and "./.github/workflows/ci-leaf-stub-leg.yml" in called
    # A lane that fails on purpose does not fail the run, and only the self-test may ask for
    # that: a real lane's failure always fails its run.
    assert workflow["jobs"]["lane-fails"]["with"]["failure-expected"] is True
    lane = yaml.safe_load((REPO / ".github/workflows/lane.yml").read_text())["jobs"]["lane"]
    assert lane["continue-on-error"] == "${{ inputs.failure-expected }}"
    for caller, job, body in _lane_callers():
        if (caller, job) != (_LEAF_CHECK, "lane-fails"):
            assert "failure-expected" not in body["with"], f"{caller}:{job}"


def test_the_reusable_workflows_are_checked_only_after_every_action_is():
    """Level 1's jobs need level 0's gate, which needs every composite action's check: a broken
    action is reported as itself, not as a lane that failed for an unclear reason."""
    _text, workflow = _leaf_check()
    jobs = workflow["jobs"]
    for job in ("lane", "lane-fails", "release-publication"):
        assert jobs[job]["needs"] == ["scope", "level-0"], job
    for job in ("lane", "lane-fails"):
        assert "if" not in jobs[job], job
    # The stand-in leg also needs the publication a dry run skips, and still runs (as the
    # release's `publish` needs its PyPI jobs).
    assert jobs["release-dry-run"]["needs"] == ["scope", "level-0", "release-publication"]
    assert "!cancelled()" in jobs["release-dry-run"]["if"]
    level_zero = set(jobs["level-0"]["needs"])
    assert level_zero == {
        job for job, body in jobs.items() if str(body.get("name", "")).startswith("action / ")
    }
    assert len(level_zero) == 24
    assert jobs["level-1"]["needs"] == ["lane-results", "release-results"]


def test_no_proof_job_fails_on_purpose_uncontained_and_no_needed_job_is_contained():
    """A workflow that is red by design trains everyone to ignore red, so the proof has none:
    its one deliberate failure (a lane) is contained. And containment is never put on a job
    whose failure a later job's condition must see -- a job that fails under continue-on-error
    shows `success` to the job that needs it (run 37983239912)."""
    assert not (REPO / ".github" / "workflows" / "ci-leaf-red-check.yml").exists()
    for path in WORKFLOWS:
        jobs = yaml.safe_load(path.read_text())["jobs"]
        needed = set()
        for body in jobs.values():
            needs = body.get("needs") or []
            needed |= {needs} if isinstance(needs, str) else set(needs)
        for job, body in jobs.items():
            if "continue-on-error" in body:
                assert job not in needed, f"{path.name}:{job} is contained and needed"


def test_the_primer_names_only_guards_actions_and_scripts_that_exist():
    """.github/CI.md states each rule beside the test that holds it. A rule whose test was
    renamed or removed would read as held when it is not."""
    primer = (REPO / ".github" / "CI.md").read_text()
    cited = set(re.findall(r"`(test_[a-z0-9_]+)`", primer))
    assert len(cited) >= 12
    defined = set()
    for path in (REPO / "tests" / "unit").glob("test_*.py"):
        defined |= set(re.findall(r"^def (test_[a-z0-9_]+)\(", path.read_text(), re.M))
    assert cited <= defined, sorted(cited - defined)
    # Every action is in the map, and nothing is in the map that is not an action.
    actions = {path.parent.name for path in (REPO / ".github" / "actions").glob("*/action.yml")}
    assert set(re.findall(r"^\| `([a-z-]+)` \|", primer, re.M)) == actions
    for path in re.findall(r"`((?:scripts/ci|\.github/workflows)/[\w./-]+\.(?:py|yml))`", primer):
        assert (REPO / path).exists(), path


def test_the_repository_front_page_is_the_product_readme():
    """GitHub renders .github/README.md in preference to the root README.md. The CI primer once
    lived there and took the repository's front page; it is .github/CI.md now."""
    assert not (REPO / ".github" / "README.md").exists()
    assert (REPO / ".github" / "CI.md").exists()
    assert not (REPO / "docs" / "README.md").exists()
    assert (REPO / "README.md").exists()


def test_a_job_checks_out_the_commit_its_workflow_came_from_or_the_one_it_was_asked_for():
    # A job's local actions (./.github/actions/...) and lane scripts are read from what it
    # checked out. The nightly warehouse job once checked out a named branch, `integration`:
    # with the workflow from main and the tree from a branch that had none of main's actions,
    # its first `uses:` could not be found. A checkout therefore names no branch -- only the
    # ref a caller or a dispatch passed, or the run's own commit.
    named = []
    for where, step in _steps():
        if not str(step.get("uses", "")).startswith("actions/checkout@"):
            continue
        ref = (step.get("with") or {}).get("ref")
        if ref is None:
            continue
        if (step.get("with") or {}).get("repository"):
            # Another repository (the ServiceNow adapter a lane builds, REQ-1954): no action of
            # this one is read from it, and it too names no branch -- only a ref it was given.
            if not re.fullmatch(r"\$\{\{ inputs\.\w+ \}\}", str(ref)):
                named.append(f"{where}: ref {ref!r}")
            continue
        if not re.fullmatch(r"\$\{\{ inputs\.ref \|\| (github\.sha|'') \}\}", str(ref)):
            named.append(f"{where}: ref {ref!r}")
    assert named == []


def test_no_workflow_is_started_by_a_push_to_a_branch_nobody_pushes_to():
    # `integration` was where work was pushed before main; nothing moves it now. A push starts a
    # workflow on main, on a release branch, or on a ci/** proving branch.
    allowed = {"main", "release/**", "ci/**"}
    other = []
    for path in WORKFLOWS:
        triggers = yaml.safe_load(path.read_text())[True]
        push = triggers.get("push") if isinstance(triggers, dict) else None
        for branch in (push or {}).get("branches") or []:
            if branch not in allowed:
                other.append(f"{path.name}: {branch}")
    assert other == []


_UI_LANES = ("ui-e2e-core.yml", "ui-e2e-trino.yml", "ui-e2e-swap-amd64.yml")


@pytest.mark.parametrize("workflow", _UI_LANES)
def test_a_ui_lane_can_be_run_for_named_specs_only(workflow):
    """A dispatch may name the specs to retest (`specs`: file or file:line, space-separated);
    every job of the lane keeps its provisioning and hands Playwright only those, a job whose
    project holds none of them passing with none run, and a named spec that is not there failing
    the job before Playwright starts. Empty, the whole lane runs."""
    body = yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text())
    specs = body[True]["workflow_dispatch"]["inputs"]["specs"]
    assert (specs["type"], specs["required"], specs["default"]) == ("string", False, "")
    # The lane's jobs; the Trino lanes' plugin-priming job runs no Playwright.
    lanes = {j: g for j, g in body["jobs"].items() if g.get("uses") == _LANE_WORKFLOW}
    assert lanes, workflow
    for job, given in lanes.items():
        with_ = given["with"]
        assert "PROVISA_E2E_SPECS=${{ inputs.specs }}" in with_["env"].splitlines(), job
        run = with_["run"]
        assert run.startswith('for spec in $PROVISA_E2E_SPECS; do test -f "${spec%%:*}"'), job
        assert run.endswith("$PROVISA_E2E_SPECS ${PROVISA_E2E_SPECS:+--pass-with-no-tests}"), job


_CORE_SELECTION = ["--project=core", "--project=core-provisioning"]
# Each job that hands Playwright a dispatch's named specs: its workflow, the variable they come
# in, and the selection a line target is looked for in -- every project of the lane, no shard.
_TARGETED_UI_JOBS = [
    ("ui-e2e-core.yml", "playwright", "PROVISA_E2E_SPECS", _CORE_SELECTION),
    ("ui-e2e-core.yml", "provisioning", "PROVISA_E2E_SPECS", _CORE_SELECTION),
    ("ui-e2e-trino.yml", "playwright", "PROVISA_E2E_SPECS", ["--project=trino"]),
    (
        "ui-e2e-swap-amd64.yml",
        "playwright",
        "PROVISA_E2E_SPECS",
        ["--project=swap", "-g", "exasol|saphana"],
    ),
    (
        "integration-suite-lanes.yml",
        "warehouse-ui",
        "PROVISA_UI_SPECS",
        ["--project=warehouse"],
    ),
]


def _targeted_ui_run(
    tmp_path: Path, workflow: str, job: str, variable: str, targets: str
) -> tuple[subprocess.CompletedProcess, list[list[str]], list[list[str]]]:
    """Runs a UI job's own command with `npx` standing in for Playwright, whose `--list` finds a
    test at every line but 266. Returns the outcome, the listings and the test runs."""
    body = yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text())
    ui = tmp_path / "provisa-ui"
    (ui / "e2e").mkdir(parents=True)
    for name in ("a", "b"):
        (ui / "e2e" / f"{name}.spec.ts").write_text("")
    (tmp_path / "scripts").symlink_to(REPO / "scripts")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").symlink_to(sys.executable)
    calls = tmp_path / "calls"
    calls.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npx = bin_dir / "npx"
    npx.write_text(
        "#!/usr/bin/env bash\n"
        f"(IFS=$'\\t'; echo \"$*\") >> '{calls}'\n"
        '[[ " $* " != *" --list "* || "${!#}" != *:266 ]]\n'
    )
    npx.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        variable: targets,
        "PROVISA_E2E_SHARD": "1/2",
        "PROVISA_PYSPY": "",
    }
    done = subprocess.run(  # noqa: S603 — the job's own command
        ["bash", "-eo", "pipefail", "-c", body["jobs"][job]["with"]["run"]],  # noqa: S607
        cwd=ui,
        env=env,
        capture_output=True,
        text=True,
    )
    made = [line.split("\t") for line in calls.read_text().splitlines()]
    listed = [c for c in made if "--list" in c]
    return done, listed, [c for c in made if "--list" not in c]


@pytest.mark.parametrize(("workflow", "job", "variable", "selection"), _TARGETED_UI_JOBS)
def test_a_line_target_no_test_starts_at_fails_the_ui_lane(
    tmp_path, workflow, job, variable, selection
):
    """A file:line target whose test moved ran nothing and passed (run 50815826758:
    e2e/demo-tour-walk.spec.ts:266, the test at :285). It fails the job, by name, before
    Playwright runs, also beside targets that match."""
    for case, targets in enumerate(
        ("e2e/a.spec.ts:266", "e2e/a.spec.ts:285 e2e/b.spec.ts:266 e2e/b.spec.ts")
    ):
        done, _, ran = _targeted_ui_run(tmp_path / str(case), workflow, job, variable, targets)
        assert done.returncode != 0, targets
        assert ran == [], targets
        stale = next(t for t in targets.split() if t.endswith(":266"))
        assert f"::error::{stale} selects no test in this lane" in done.stdout


@pytest.mark.parametrize(("workflow", "job", "variable", "selection"), _TARGETED_UI_JOBS)
def test_only_line_targets_are_looked_for_and_in_the_whole_lane(
    tmp_path, workflow, job, variable, selection
):
    """Each line target is listed on its own, in every project of the lane and in no shard: a job
    or a shard that holds none of the named tests still passes. A whole file is never listed, so
    one with no test in a shard stays allowed; so does a run that names nothing."""
    named = "e2e/a.spec.ts:285 e2e/b.spec.ts"
    done, listed, ran = _targeted_ui_run(tmp_path / "line", workflow, job, variable, named)
    assert done.returncode == 0, done.stderr
    assert listed == [
        ["playwright", "test", "--list", "--reporter=list", *selection, "e2e/a.spec.ts:285"]
    ]
    assert len(ran) == 1 and [a for a in ran[0] if ".spec.ts" in a] == named.split()
    for case, targets in (("file", "e2e/a.spec.ts e2e/b.spec.ts"), ("whole", "")):
        done, listed, ran = _targeted_ui_run(tmp_path / case, workflow, job, variable, targets)
        assert (done.returncode, listed, len(ran)) == (0, [], 1), done.stderr


def _refusal_step():
    job = yaml.safe_load((REPO / ".github/workflows/focused-tests.yml").read_text())["jobs"][
        "python"
    ]
    steps = job["steps"]
    step = next(s for s in steps if s.get("name") == "Refuse integration files")
    # It runs before anything is checked out or installed.
    assert steps.index(step) == 0
    assert step["env"] == {"TESTS": "${{ inputs.python }}"}
    return step["run"]


def _refusal(tests: str):
    import subprocess

    return subprocess.run(
        ["bash", "-c", _refusal_step()],
        env={"TESTS": tests, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "tests",
    [
        "tests/integration/test_x.py",
        "tests/unit/test_a.py tests/integration/test_x.py::test_one",
        "./tests/integration/sub/test_y.py",
        "tests/steps/steps_security.py",
        "tests/features/a.feature",
        "tests/e2e/test_z.py::test_one",
    ],
)
def test_focused_tests_refuses_an_integration_file_by_name(tests):
    """An integration file is refused at once, named, with the run that does take it."""
    done = _refusal(tests)
    assert done.returncode == 1
    named = next(t for t in tests.split() if not t.startswith("tests/unit"))
    assert f"::error::{named} is an integration, steps, features or e2e test" in done.stdout
    assert "Integration suite workflow" in done.stdout


def test_focused_tests_passes_files_that_need_no_stack():
    done = _refusal("tests/unit/test_a.py tests/unit/test_b.py::test_c")
    assert done.returncode == 0 and done.stdout == ""


def _missing_step():
    job = yaml.safe_load((REPO / ".github/workflows/focused-tests.yml").read_text())["jobs"][
        "python"
    ]
    steps = job["steps"]
    step = next(s for s in steps if s.get("name") == "Refuse missing files")
    names = [s.get("name") or s.get("uses") for s in steps]
    # After the checkout it reads, before any setup or the run.
    assert names.index("actions/checkout@v4") < steps.index(step) < names.index("Set up Python")
    assert step["env"] == {"TESTS": "${{ inputs.python }}"}
    return step["run"]


def _missing(tests: str, cwd: Path):
    import subprocess

    return subprocess.run(
        ["bash", "-c", _missing_step()],
        env={"TESTS": tests, "PATH": "/usr/bin:/bin"},
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_focused_tests_refuses_a_missing_file_by_name(tmp_path):
    """A named file missing on the branch fails the run by name: under xdist it otherwise empties
    the whole collection into "no tests ran" (runs 48352683291, 48357918272)."""
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "tests/unit/test_a.py").write_text("")
    done = _missing("tests/unit/test_a.py tests/unit/test_gone.py::test_one", tmp_path)
    assert done.returncode == 1
    assert "::error::tests/unit/test_gone.py does not exist on this branch" in done.stdout
    assert "test_a.py" not in done.stdout


def test_focused_tests_passes_files_that_exist(tmp_path):
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "tests/unit/test_a.py").write_text("")
    (tmp_path / "tests/unit/test_b.py").write_text("")
    done = _missing("tests/unit/test_a.py tests/unit/test_b.py::test_c", tmp_path)
    assert done.returncode == 0 and done.stdout == ""


def test_the_microsoft_365_lane_reads_its_secrets_from_the_live_environment_and_checks_them():
    """The repository is at GitHub's 100-secret cap: the live lanes' secrets move to the `live`
    environment (maintainer 2026-11-10). The microsoft_365 job names that environment, reads the
    same secret names, and still fails by name, before the lane runs, when one is missing.
    The tenant has one mailbox, the maintainer's: no second address is read from any secret."""
    path = REPO / ".github" / "workflows" / "integration-suite-lanes.yml"
    job = yaml.safe_load(path.read_text())["jobs"]["microsoft_365"]
    assert job["environment"] == "live"
    required = (
        "M365_TENANT_ID",
        "M365_CLIENT_ID",
        "M365_CLIENT_SECRET",
        "M365_TEST_MAILBOXES",
    )
    for name in required:
        assert job["env"][name] == f"${{{{ secrets.{name} }}}}", name
    names = [s.get("name") for s in job["steps"]]
    assert names.index("Credentials present") < names.index("Run lane")
    check = job["steps"][names.index("Credentials present")]["run"]
    loop = re.search(r"for v in (.*?); do", check, re.S)
    assert loop is not None and set(loop.group(1).split()) == set(required)
    assert "exit 1" in check and "environment live" in check


def test_the_odbc_install_refreshes_only_microsofts_package_list():
    """A full `apt-get update` reaches every Ubuntu mirror: an outage there failed the ODBC step
    (run 43036808445) though msodbcsql18 is Microsoft's. The retry and timeout options stay."""
    body = yaml.safe_load((REPO / ".github" / "actions" / "mssql-odbc" / "action.yml").read_text())

    # The one step that refreshes a package list (J1189b split the install into resolve, cache and
    # install steps; only the resolve step runs `apt-get update`).
    def _code(step: dict) -> list[str]:
        script = re.sub(r"\\\n\s*", " ", step.get("run", ""))
        return [line for line in script.splitlines() if not line.lstrip().startswith("#")]

    refreshing = [
        s
        for s in body["runs"]["steps"]
        if any("apt-get" in line and " update" in line for line in _code(s))
    ]
    (step,) = refreshing
    script = re.sub(r"\\\n\s*", " ", step["run"])
    updates = [line for line in _code(step) if "apt-get" in line and " update" in line]
    assert len(updates) == 1
    for option in (
        "-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/mssql-release.list",
        "-o Dir::Etc::sourceparts=-",
        "-o APT::Get::List-Cleanup=0",
        "$APT_OPTS",
    ):
        assert option in updates[0], option
    assert "$CURL_OPTS" in script
    assert "APT_OPTS" in step["env"] and "CURL_OPTS" in step["env"]


def test_the_suite_prepare_install_asks_again_for_a_fetch_that_times_out():
    """Five demo walks of run 46423385171 failed at once (apt exit 100) on one gocryptfs .deb
    security.ubuntu.com did not send ("Could not wait for server fd"): the lane's prepare step
    installs with the retry and timeout options the mssql-odbc action's APT_OPTS carries."""
    script = re.sub(
        r"\\\n\s*", " ", (REPO / "scripts" / "ci" / "lanes" / "suite-prepare.sh").read_text()
    )
    installs = [
        line
        for line in script.splitlines()
        if "apt-get" in line and " install" in line and not line.lstrip().startswith("#")
    ]
    assert installs, "suite-prepare.sh installs nothing with apt-get"
    for line in installs:
        for option in (
            "-o Acquire::Retries=5",
            "-o Acquire::http::Timeout=30",
            "-o Acquire::https::Timeout=30",
        ):
            assert option in line, (option, line)


def test_every_odbc_install_goes_through_the_one_action_that_refreshes_only_microsofts_list():
    """No workflow installs msodbcsql18 itself: the action is the one place that does."""
    for path in WORKFLOWS:
        assert "msodbcsql18" not in path.read_text(), path.name
    users = [p.name for p in WORKFLOWS if "./.github/actions/mssql-odbc" in p.read_text()]
    assert users, "no workflow uses the mssql-odbc action"


def test_no_workflow_or_action_installs_playwright_with_a_full_apt_refresh():
    """`playwright install --with-deps` runs a full `apt-get update`, which fails (apt exit 100)
    when an Ubuntu mirror is unreachable. The runner image carries Chromium's system libraries,
    so every install is plain `playwright install chromium`, through the setup-ui action."""
    for path in [*WORKFLOWS, *ACTIONS]:
        for line in path.read_text().splitlines():
            if line.lstrip().startswith("#"):
                continue
            assert "--with-deps" not in line or "playwright" not in line, f"{path.name}: {line}"
        assert "chromium-with-deps" not in path.read_text(), path.name
    action = yaml.safe_load((REPO / ".github" / "actions" / "setup-ui" / "action.yml").read_text())
    commands = [s["run"] for s in action["runs"]["steps"] if "playwright" in s.get("run", "")]
    assert commands == ["npx playwright install chromium"]


@pytest.mark.parametrize("name", ["ui-e2e-trino.yml", "ui-e2e-swap-amd64.yml"])
def test_the_trino_and_swap_ui_lanes_install_plain_chromium(name):
    body = yaml.safe_load((REPO / ".github" / "workflows" / name).read_text())
    (job,) = [j for j in body["jobs"].values() if j.get("uses") == _LANE_WORKFLOW]
    assert job["with"]["ui"] == "chromium"
    # The lane mounts the plugin jars a job of the same run primed; its stack script fetches none.
    assert job["with"]["trino-plugins"] is True and "trino-plugins" in job["needs"]


_MSSQL_ODBC = REPO / ".github" / "actions" / "mssql-odbc" / "action.yml"


def _odbc_steps() -> list[dict]:
    return yaml.safe_load(_MSSQL_ODBC.read_text())["runs"]["steps"]


def test_the_mssql_odbc_action_caches_the_deb_set():
    """An Ubuntu archive outage (runs 43056312618, 43059293707) must not fail the install: the
    msodbcsql18 .deb set is cached."""
    caches = [s for s in _odbc_steps() if str(s.get("uses", "")).startswith("actions/cache")]
    assert len(caches) == 1
    assert caches[0]["with"]["path"] and caches[0]["with"]["key"]
    miss = next(s for s in _odbc_steps() if "!= 'true'" in s.get("if", ""))
    assert "--download-only" in miss["run"]
    assert "/var/cache/apt/archives/*.deb" in miss["run"]


def test_a_mssql_odbc_cache_hit_installs_offline():
    hit = next(s for s in _odbc_steps() if "== 'true'" in s.get("if", ""))
    assert "cache-hit" in hit["if"]
    assert "dpkg -i" in hit["run"]
    assert not re.search(r"apt-get|curl|apt update", hit["run"]), "a hit must not touch the network"
    assert "ACCEPT_EULA=Y" in hit["run"]


def test_the_mssql_odbc_cache_is_looked_up_without_the_network():
    """packages.microsoft.com answered 403 to every retry (run 49298153167) and failed the lane
    before the cache was asked, though the .deb set was cached: nothing before the cache lookup
    may reach a package archive."""
    steps = _odbc_steps()
    lookup = next(
        i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/cache")
    )
    assert lookup > 0
    for step in steps[:lookup]:
        code = "\n".join(
            line for line in step["run"].splitlines() if not line.lstrip().startswith("#")
        )
        assert not re.search(r"curl|https?://|apt-get [^\n]*update", code), step["name"]
        for line in code.replace("\\\n", " ").splitlines():
            assert "apt-get" not in line or " install -s " in line, line


def test_the_mssql_odbc_cache_key_includes_the_package_versions():
    steps = _odbc_steps()
    resolve = next(s for s in steps if s.get("id") == "resolve")
    cache = next(s for s in steps if str(s.get("uses", "")).startswith("actions/cache"))
    assert cache["with"]["key"] == "${{ steps.resolve.outputs.key }}"
    assert re.fullmatch(r"18(\.\d+){3}-\d+", resolve["env"]["MSODBC_VERSION"])
    assert 'msodbc_version="$MSODBC_VERSION"' in resolve["run"]
    miss = next(s for s in steps if "!= 'true'" in s.get("if", ""))
    assert miss["env"]["MSODBC_VERSION"] == "${{ steps.resolve.outputs.version }}"
    installs = [line for line in miss["run"].splitlines() if " install -y" in line]
    assert len(installs) == 2
    for line in installs:
        assert '"msodbcsql18=$MSODBC_VERSION"' in line, (
            "the cached set is the version its key names"
        )
    assert "msodbcsql18-${msodbc_version}" in resolve["run"]
    assert "install -s" in resolve["run"] and "sha256sum" in resolve["run"]
    assert "deps-${deps_hash}" in resolve["run"]


def test_the_mssql_odbc_install_keeps_its_retries_and_has_no_fallback():
    for step in _odbc_steps():
        if "run" not in step:
            continue
        assert "|| true" not in step["run"] and "continue-on-error" not in step
    miss = next(s for s in _odbc_steps() if "!= 'true'" in s.get("if", ""))
    assert "Acquire::Retries=5" in miss["env"]["APT_OPTS"]
    assert "ACCEPT_EULA=Y" in miss["run"]


def _npm_audit_gate():
    spec = importlib.util.spec_from_file_location(
        "npm_audit_gate", REPO / "scripts/ci/npm_audit_gate.py"
    )
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


def test_the_cve_audit_runs_the_npm_gate_over_every_npm_lockfile():
    """Every committed npm lockfile is audited, from the lockfile alone (no install)."""
    job = yaml.safe_load((REPO / ".github/workflows/cve-audit.yml").read_text())["jobs"][
        "npm-audit"
    ]
    setup = next(s for s in job["steps"] if s.get("uses") == "./.github/actions/setup-ui")
    assert setup["with"]["install"] == "false"
    runs = [s["run"] for s in job["steps"] if "scripts/ci/npm_audit_gate.py" in s.get("run", "")]
    assert len(runs) == 1
    audited = set(runs[0].split("npm_audit_gate.py", 1)[1].split())
    lockfiles = {
        str(p.parent.relative_to(REPO))
        for pattern in ("*/package-lock.json", "*/*/package-lock.json")
        for p in REPO.glob(pattern)
        if "node_modules" not in p.parts
    }
    assert lockfiles and audited == lockfiles


def test_the_npm_gate_allow_list_names_dev_advisories_with_a_reason():
    for ghsa, why in _npm_audit_gate().ALLOW.items():
        assert re.fullmatch(r"GHSA(-[23456789cfghjmpqrvwx]{4}){3}", ghsa), ghsa
        assert len(why.split()) >= 8, f"{ghsa}: say which package carries it and what blocks it"


def _audit_report(*advisories: tuple[str, str, str]) -> dict:
    """An npm audit --json report holding (package, severity, GHSA id) advisories."""
    vulns: dict = {}
    for package, severity, ghsa in advisories:
        via = {
            "name": package,
            "severity": severity,
            "title": "t",
            "url": f"https://github.com/advisories/{ghsa}",
        }
        vulns.setdefault(package, {"via": []})["via"].append(via)
    return {"vulnerabilities": vulns}


def test_the_npm_gate_fails_a_production_advisory_even_when_allowed():
    gate = _npm_audit_gate()
    prod = _audit_report(("dompurify", "high", "GHSA-aaaa-bbbb-cccc"))
    problems = gate.violations(
        [("ui", prod, prod)], {"GHSA-aaaa-bbbb-cccc": "listed by mistake for a prod package"}
    )
    assert any("production GHSA-aaaa-bbbb-cccc" in p for p in problems)


def test_the_npm_gate_passes_an_allowed_dev_advisory_and_fails_an_unlisted_one():
    gate = _npm_audit_gate()
    full = _audit_report(
        ("vite", "critical", "GHSA-aaaa-bbbb-cccc"), ("zod", "high", "GHSA-dddd-eeee-ffff")
    )
    problems = gate.violations([("ui", full, _audit_report())], {"GHSA-aaaa-bbbb-cccc": "why"})
    assert problems == ["ui: dev-only GHSA-dddd-eeee-ffff zod high: t (not in ALLOW)"]


def test_the_npm_gate_ignores_moderate_and_fails_a_stale_allow_entry():
    gate = _npm_audit_gate()
    full = _audit_report(("glob", "moderate", "GHSA-aaaa-bbbb-cccc"))
    assert gate.violations([("ui", full, full)], {}) == []
    stale = gate.violations([("ui", full, full)], {"GHSA-aaaa-bbbb-cccc": "why"})
    assert stale == [
        "ALLOW names GHSA-aaaa-bbbb-cccc, which no dev-only advisory matches: remove it"
    ]


# Node: the repository's one pin is the root .nvmrc. CI, the image's renderer stage and the NixOS
# guest build on it, so a bump in one place without the others fails here.
_NVMRC = REPO / ".nvmrc"


def _node_pin() -> str:
    return _NVMRC.read_text().strip()


def _setup_node_steps():
    for where, step in _steps():
        yield where, step
    for action in ACTIONS:
        for step in yaml.safe_load(action.read_text())["runs"]["steps"]:
            yield f"{action.parent.name}:{step.get('name') or step.get('uses')}", step


def test_node_is_pinned_once_at_the_repository_root():
    import subprocess

    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--", "*.nvmrc", ".nvmrc"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert tracked == [".nvmrc"], f"Node pins tracked: {tracked}; the one pin is the root .nvmrc"
    assert re.fullmatch(r"\d+\.\d+\.\d+", _node_pin()), f".nvmrc is {_node_pin()!r}, not x.y.z"


def test_every_setup_node_reads_the_nvmrc_and_hard_codes_no_version():
    setup_node = 0
    for where, step in _setup_node_steps():
        with_ = step.get("with") or {}
        assert "node-version" not in with_, (
            f"{where} hard-codes node-version {with_['node-version']}"
        )
        if (step.get("uses") or "").startswith("actions/setup-node"):
            setup_node += 1
            assert with_.get("node-version-file") == ".nvmrc", (
                f"{where} sets up Node without node-version-file: .nvmrc"
            )
    assert setup_node, "no actions/setup-node step found"


def test_no_workflow_or_action_names_a_node_version_anywhere():
    for path in [*WORKFLOWS, *ACTIONS]:
        for n, line in enumerate(path.read_text().splitlines(), 1):
            assert not re.search(r"\bnode-version\s*:", line), f"{path.name}:{n}: {line.strip()}"


@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.dev"])
def test_the_images_node_is_the_nvmrc(dockerfile):
    """Every node stage (graph-render, ui-build) runs the .nvmrc's Node."""
    tags = re.findall(r"^FROM node:(\S+?)-", (REPO / dockerfile).read_text(), flags=re.M)
    assert tags, f"{dockerfile} has no node stage"
    assert set(tags) == {_node_pin()}, f"{dockerfile} node images {tags}, .nvmrc {_node_pin()}"


@pytest.mark.parametrize("nix_file", ["configuration.nix", "dev-shell.nix"])
def test_the_nixos_guests_node_is_the_nvmrc_major(nix_file):
    # The NixOS guest, and the root flake's development shell.
    nix = (REPO / "packaging" / "nixos" / nix_file).read_text()
    majors = re.findall(r"\bnodejs_(\d+)\b", nix)
    assert majors == [_node_pin().split(".")[0]], f"nix nodejs {majors}, .nvmrc {_node_pin()}"


def test_nixos_vm_staging_reads_source_from_host_not_9p_mount():
    """The nixos-vm action must not use 'cp -r /mnt/src' in the guest.

    /mnt/src is a virtio-9p mount.  GNU cp calls readlink() on each symlink it
    encounters while traversing the tree; the 9P kernel driver returns ELOOP for
    relative symlinks that traverse multiple directory levels, so every VM leg
    fails with "Too many levels of symbolic links".  The staging step must read
    the source tree on the HOST runner (native FS) and push it into the guest —
    e.g. via a tar pipe — so that readlink() never runs against the 9P mount.

    # REQ-1900 (NixOS install tested in CI)
    """
    action = yaml.safe_load((REPO / ".github" / "actions" / "nixos-vm" / "action.yml").read_text())
    steps = action.get("runs", {}).get("steps", [])
    for step in steps:
        run = step.get("run", "")
        assert "cp -r /mnt/src" not in run, (
            f"Step '{step.get('name')}': 'cp -r /mnt/src' in the guest fails with ELOOP "
            f"on virtio-9p for relative symlinks.  Stage from the host side instead "
            f"(e.g. tar -C \"$GITHUB_WORKSPACE\" -cf - . | ssh … vm 'mkdir ~/provisa && tar …')."
        )


def test_tracked_symlinks_targets_exist():
    """Every tracked symlink must point to an existing file or directory."""
    result = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-s"],
        capture_output=True,
        text=True,
        check=True,
    )
    broken: list[str] = []
    for line in result.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0] == "120000":
            _mode, sha, _stage, path = parts
            target = subprocess.run(
                ["git", "-C", str(REPO), "cat-file", "blob", sha],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            link_path = REPO / path
            resolved = (link_path.parent / target).resolve()
            if not resolved.exists():
                broken.append(f"{path} -> {target} (resolved: {resolved})")
    assert not broken, "broken symlink targets:\n" + "\n".join(broken)


def test_the_uis_engines_admit_the_nvmrc():
    import json

    engines = json.loads((REPO / "provisa-ui" / "package.json").read_text())["engines"]["node"]
    floor = re.fullmatch(r">=(\d+)\.(\d+)\.(\d+)", engines)
    assert floor, f"provisa-ui engines.node is {engines!r}, expected >=x.y.z"
    pin = tuple(int(x) for x in _node_pin().split("."))
    assert tuple(int(x) for x in floor.groups()) <= pin, f"engines {engines} refuses .nvmrc {pin}"


# --- the Trino plugin jars: primed once per workflow run, restored before every test ------------

_PLUGINS_ACTION = "./.github/actions/trino-plugins"
_LANE_WORKFLOW = "./.github/workflows/lane.yml"


def _plugin_phases(body: dict) -> list[str]:
    """The plugin-cache phases a job runs: its own action steps, or `restore` for a call of the
    lane workflow with trino-plugins switched on (literally or by an expression)."""
    if body.get("uses") == _LANE_WORKFLOW:
        return ["restore"] if (body.get("with") or {}).get("trino-plugins", False) else []
    return [
        (s.get("with") or {}).get("phase")
        for s in body.get("steps") or []
        if s.get("uses") == _PLUGINS_ACTION
    ]


def _needed(jobs: dict, job: str) -> set[str]:
    """Every job ``job`` waits for, directly or through another."""
    seen: set[str] = set()
    todo = [job]
    while todo:
        needs = jobs[todo.pop()].get("needs") or []
        for n in [needs] if isinstance(needs, str) else needs:
            if n not in seen:
                seen.add(n)
                todo.append(n)
    return seen


def test_every_plugin_restore_waits_for_a_job_that_primed_the_cache():
    """Release 510 (run 44081179966): each parallel lane missed an evicted plugin cache and
    fetched the jars from Maven Central inside collection at the same moment; core 17/18 got HTTP
    429 as an INTERNALERROR. Now one job per workflow run primes the cache (`phase: prime`: a hit,
    or one download, checksum-verified, saved at once) and every job that restores it (`phase:
    restore`, which takes a missed entry from the run's artifact and verifies each jar) waits for that job, so the cache step
    precedes pytest and no lane ever downloads."""
    restoring = []
    for path in WORKFLOWS:
        if path.name == "lane.yml":
            continue  # the callee: each caller's job is checked where it calls it
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        primers = {j for j, body in jobs.items() if "prime" in _plugin_phases(body)}
        assert len(primers) <= 1, f"{path.name}: Trino plugins primed by {sorted(primers)}"
        for job, body in jobs.items():
            phases = _plugin_phases(body)
            if path.name == "pgwire-bundle-cache.yml":
                assert set(phases) <= {"keep"}, f"{path.name}:{job}: {phases}"
                continue
            # A matrix job that uses the jars itself keeps them: its legs' primes would replace
            # one another's artifact.
            matrix = "matrix" in (body.get("strategy") or {})
            allowed = {"keep", "restore"} if matrix else {"prime", "restore"}
            assert set(phases) <= allowed, f"{path.name}:{job}: {phases}"
            if "restore" in phases and "prime" not in phases:
                restoring.append(f"{path.name}:{job}")
                assert _needed(jobs, job) & primers, (
                    f"{path.name}:{job} restores the Trino plugins without waiting for a job "
                    f"that primes them (primers here: {sorted(primers)})"
                )
    assert restoring, "no job restores the Trino plugins"


def test_a_plugin_cache_miss_is_answered_by_the_runs_artifact_not_a_failure_or_a_download():
    """Runs 44942101401 and 44940962731: the cache entry the priming job saved was evicted before
    the lane's restore, which failed on the miss. The cache is branch-scoped and evictable; the
    run's own artifact is not. Priming uploads the verified jars; a restore that missed takes
    them from there."""
    steps = yaml.safe_load(
        (REPO / ".github" / "actions" / "trino-plugins" / "action.yml").read_text()
    )["runs"]["steps"]
    for s in steps:
        if str(s.get("uses", "")).startswith("actions/cache/restore"):
            assert s["with"]["fail-on-cache-miss"] is False, s["name"]
    names = [s.get("name") for s in steps]
    down = steps[names.index("Download the run's Trino plugins")]
    up = steps[names.index("Upload the run's Trino plugins")]
    assert down["uses"].startswith("actions/download-artifact")
    assert up["uses"].startswith("actions/upload-artifact")
    assert down["with"]["name"] == up["with"]["name"]
    assert "restore" in down["if"] and "prime" in up["if"]
    assert names.index("Download the run's Trino plugins") < names.index("Verify Trino plugins")
    assert names.index("Upload the run's Trino plugins") > names.index(
        "Verify the provisa-functions plugin"
    )


def test_the_plugin_jars_are_cached_by_their_pin_and_downloaded_only_on_a_miss():
    """Run 45293530114: the priming job missed the cache and Maven Central refused the first jar
    with HTTP 429. The jars are cached under a key made of the pinned versions
    (tests/trino_plugins.py), the restore comes first, and the download (whose 429s are retried a
    bounded number of times, tests/unit/test_trino_plugins_pinned.py) and the save run only in the
    priming phase on a miss, under the same key."""
    steps = yaml.safe_load(
        (REPO / ".github" / "actions" / "trino-plugins" / "action.yml").read_text()
    )["runs"]["steps"]
    names = [s.get("name") for s in steps]
    pin = steps[names.index("Trino plugin pin")]
    restore = steps[names.index("Restore Trino plugins")]
    download = steps[names.index("Download Trino plugins")]
    save = steps[names.index("Cache Trino plugins")]
    assert "tests/trino_plugins.py" in pin["run"]
    assert restore["uses"].startswith("actions/cache/restore@")
    assert save["uses"].startswith("actions/cache/save@")
    key = restore["with"]["key"]
    assert "${{ steps.trino-pin.outputs.version }}" in key and key.endswith("-jars")
    assert save["with"]["key"] == key and save["with"]["path"] == restore["with"]["path"]
    miss = "inputs.phase != 'restore' && steps.trino-plugins.outputs.cache-hit != 'true'"
    own = steps[names.index("Whether this ref saves its own copy")]
    assert download["if"] == miss and own["if"] == miss
    assert save["if"] == "steps.own.outputs.save == 'true'"
    assert download["run"] == "python3 tests/trino_plugins.py fetch"
    assert (
        names.index("Trino plugin pin")
        < names.index("Restore Trino plugins")
        < names.index("Whether this ref saves its own copy")
        < names.index("Download Trino plugins")
        < names.index("Cache Trino plugins")
        < names.index("Verify Trino plugins")
    )


_TRINO_PINS = """_TRINO_PLUGIN_VERSION = "1.0.0"
_TRINO_PLUGINS = ("trino-sharepoint", "trino-file")
_TRINO_PLUGIN_VERSIONS = {"trino-file": "1.1.0"}
"""


def _trino_step_outputs(tmp_path: Path, step_id: str, pins: str, env: dict[str, str]) -> dict:
    """The outputs of a trino-plugins step run in a checkout whose trino_plugins.py is ``pins``."""
    return _action_step_outputs(
        tmp_path, "trino-plugins", step_id, "tests/trino_plugins.py", pins, env
    )


@pytest.mark.parametrize(
    "ref, mains, saved",
    [
        ("refs/heads/main", None, "true"),
        ("refs/heads/fix/x", _TRINO_PINS, "false"),
        ("refs/heads/fix/x", _TRINO_PINS.replace("1.0.0", "0.9.0"), "true"),
        ("refs/heads/fix/x", _TRINO_PINS.replace("1.1.0", "1.0.5"), "true"),
    ],
    ids=["main", "branch-with-mains-pins", "branch-with-its-own-pin", "branch-with-its-own-plugin"],
)
def test_a_branch_saves_the_trino_plugins_only_when_its_pins_differ_from_mains(
    tmp_path, ref, mains, saved
):
    """Integration run 48912189432: a new branch missed the cache and Maven Central refused
    trino-sharepoint with HTTP 429 five times, before any test. main held no entry: seven fix
    branches each held a copy of the same jars (780 MiB) in the 10 GB store."""
    version = _trino_step_outputs(tmp_path, "trino-pin", _TRINO_PINS, {})["version"]
    env = _own_step_env(tmp_path, ref, "tests/trino_plugins.py", mains)
    assert _trino_step_outputs(tmp_path, "own", _TRINO_PINS, {**env, "VERSION": version}) == {
        "save": saved
    }


def test_main_keeps_the_trino_plugins_every_branch_restores():
    """A run restores caches of its own ref and of main only. The workflow that holds the pgwire
    bundles in main's cache holds the Trino plugins and Provisa's own function plugin beside them:
    staged when a pin or an input of the build changes, restored every hour."""
    doc = yaml.safe_load((REPO / ".github/workflows/pgwire-bundle-cache.yml").read_text())
    on = doc[True]
    assert on["push"]["branches"] == ["main"]
    action = yaml.safe_load((REPO / ".github/actions/trino-plugins/action.yml").read_text())
    steps = {s["name"]: s for s in action["runs"]["steps"]}
    hashed = re.search(r"hashFiles\((.*?)\)", steps["provisa-functions key"]["env"]["KEY"])
    built_from = set(re.findall(r"'([^']+)'", hashed[1]))
    assert built_from
    assert {
        "tests/trino_plugins.py",
        ".github/actions/trino-plugins/**",
        *built_from,
    } <= set(on["push"]["paths"])
    [schedule] = on["schedule"]
    assert re.fullmatch(r"\d+ \* \* \* \*", schedule["cron"])
    # The jars are the same on every platform, and the key names none: one job keeps the entry.
    assert [p for job in doc["jobs"].values() for p in _plugin_phases(job)] == ["keep"]
    miss = "inputs.phase != 'restore' && steps.provisa-functions.outputs.cache-hit != 'true'"
    assert steps["Build the provisa-functions plugin"]["if"] == miss
    assert steps["Cache the provisa-functions plugin"]["if"] == (
        f"github.ref_type != 'tag' && {miss}"
    )
    # For the cache alone: the run's artifact is only a priming job's.
    assert steps["Upload the run's Trino plugins"]["if"] == "inputs.phase == 'prime'"


_MAVEN_JARS = "./.github/actions/maven-jars"


def _maven_jar_steps(job: dict) -> list[dict]:
    return [s["with"] for s in job.get("steps") or [] if s.get("uses") == _MAVEN_JARS]


def test_the_warehouse_lane_fetches_no_govdata_jar():
    """Nothing has read lib/calcite-govdata-all.jar since a80e576f02: an AskAmerica source is served
    by the pgwire-govdata bundle, which carries the engine. The lane fetched the 460 MB jar in every
    run, and lost one to Maven Central's 404 for it (run 49200873062)."""
    for where, step in _steps():
        assert "calcite-govdata" not in str(step) and "fetch_govdata" not in str(step), where
    lanes = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())
    warehouse = lanes["jobs"]["warehouse"]
    assert _maven_jar_steps(warehouse) == []
    assert _pgwire_step(warehouse["steps"], "restore")


def test_the_maven_jars_are_checked_on_a_hit_and_on_a_miss():
    """The entry is named by the jars' sums, and every jar is checked whether or not it was there."""
    steps = yaml.safe_load((REPO / ".github/actions/maven-jars/action.yml").read_text())["runs"][
        "steps"
    ]
    names = [s["name"] for s in steps]
    restore = steps[names.index("Restore the Maven jars")]
    check = steps[names.index("Fetch what is missing and check every jar")]
    save = steps[names.index("Cache the Maven jars")]
    assert check["if"] == "inputs.phase != 'restore'"  # whether or not the entry was there
    assert save["if"] == "steps.own.outputs.save == 'true'"
    assert save["with"] == {k: restore["with"][k] for k in ("path", "key")}
    assert names.index(restore["name"]) < names.index(check["name"]) < names.index(save["name"])


def _maven_jar_phases(body: dict) -> list[str]:
    """The maven-jars phases a job runs: its own action steps, or `restore` for a call of the lane
    workflow with maven-jars switched on."""
    if body.get("uses") == _LANE_WORKFLOW:
        return ["restore"] if (body.get("with") or {}).get("maven-jars", False) else []
    return [w["phase"] for w in _maven_jar_steps(body)]


def test_every_maven_jar_restore_waits_for_a_job_that_primed_them():
    """Integration suite run 50990508638 (release/v0.1.0-alpha.520): main's entry had been evicted,
    the suite's lanes restored nothing, and every test that loads a jar asked Maven Central itself
    at once: HTTP 429 past the waiter's limit for sqlite-jdbc and postgresql. One job per run now
    primes the jars (a hit, or one fetch, checked) and every job that restores them waits for it."""
    restoring = []
    for path in WORKFLOWS:
        if path.name in ("lane.yml", "pgwire-bundle-cache.yml", "ci-leaf-check.yml"):
            continue  # the callee, main's keeper, and the action's own check
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        primers = {j for j, body in jobs.items() if "prime" in _maven_jar_phases(body)}
        assert len(primers) <= 1, f"{path.name}: Maven jars primed by {sorted(primers)}"
        for job, body in jobs.items():
            phases = _maven_jar_phases(body)
            assert set(phases) <= {"prime", "restore"}, f"{path.name}:{job}: {phases}"
            if "restore" in phases:
                restoring.append(f"{path.name}:{job}")
                assert _needed(jobs, job) & primers, (
                    f"{path.name}:{job} restores the Maven jars without waiting for a job that "
                    f"primes them (primers here: {sorted(primers)})"
                )
    assert restoring, "no job restores the Maven jars"


def test_a_maven_jar_cache_miss_is_answered_by_the_runs_artifact_not_a_download():
    """The cache is evictable; the run's own artifact is not. Priming uploads the checked jars, and
    a restore that missed takes them from there and fetches nothing."""
    step = {"uses": _MAVEN_JARS}
    given = {"script": "tests/maven_jars.py", "path": "~/.cache/provisa-test-jars"}

    def effective(phase: str) -> list[dict]:
        return _effective_steps([{**step, "with": {**given, "phase": phase}}])

    def artifacts(phase: str, kind: str) -> list[str]:
        return [s["with"]["name"] for s in effective(phase) if kind in (s.get("uses") or "")]

    assert artifacts("prime", "upload-artifact") == [_PRIMED_ARTIFACT[_MAVEN_JARS]]
    assert artifacts("prime", "download-artifact") == []
    assert artifacts("restore", "upload-artifact") == []
    assert artifacts("restore", "download-artifact") == [_PRIMED_ARTIFACT[_MAVEN_JARS]]
    assert artifacts("keep", "upload-artifact") == artifacts("keep", "download-artifact") == []
    assert not [s for s in effective("restore") if "maven_jars.py" in str(s.get("run") or "")]
    steps = yaml.safe_load((REPO / ".github/actions/maven-jars/action.yml").read_text())["runs"][
        "steps"
    ]
    down = next(s for s in steps if "download-artifact" in str(s.get("uses")))
    assert down["if"] == "inputs.phase == 'restore' && steps.restore.outputs.cache-hit != 'true'"


def test_main_keeps_the_maven_jars_every_branch_restores():
    """Each entry a lane restores is one main holds, by the same script and path, staged when a pin
    changes and restored every hour."""
    doc = yaml.safe_load((REPO / ".github/workflows/pgwire-bundle-cache.yml").read_text())
    kept = [w for job in doc["jobs"].values() for w in _maven_jar_steps(job)]
    assert {w["phase"] for w in kept} == {"keep"}
    held = {(w["script"], w["path"]) for w in kept}
    restored = {
        (w["script"], w["path"])
        for name in ("lane.yml", "integration-suite-lanes.yml")
        for job in yaml.safe_load((REPO / ".github/workflows" / name).read_text())["jobs"].values()
        for w in _maven_jar_steps(job)
    }
    assert restored == held and len(held) == 1
    assert {
        ".github/actions/maven-jars/**",
        "provisa/core/demo_spark.py",
        "provisa/sparql/reasoner_bundle.py",
        *(script for script, _ in held),
    } <= set(doc[True]["push"]["paths"])
    suite = yaml.safe_load((REPO / ".github/workflows/integration-suite-lanes.yml").read_text())
    assert suite["jobs"]["suite"]["with"]["maven-jars"] is True


@pytest.mark.parametrize(
    "ref, mains, saved",
    [
        ("main", "", "true"),
        ("fix/x", "ours", "false"),
        ("fix/x", "another", "true"),
        ("fix/x", "", "true"),
    ],
    ids=["main", "branch-with-mains-script", "branch-with-its-own", "a-script-main-lacks"],
)
def test_a_branch_saves_the_maven_jars_only_when_its_pin_script_differs_from_mains(
    tmp_path, ref, mains, saved
):
    """The cache store holds 10 GB and was at 9.9: a branch with main's pins saves no copy."""
    script = "tests/maven_jars.py"
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "git").write_text(f'#!/bin/sh\n[ "$*" = "rev-parse HEAD:{script}" ] && echo ours\n')
    (tools / "gh").write_text(
        '#!/bin/sh\ncase "$*" in *"repos/o/r/contents/tests?ref=main"*) '
        f"echo {mains} ;; "
        "*) exit 1 ;; esac\n"
    )
    for tool in tools.iterdir():
        tool.chmod(0o755)
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "GITHUB_REF": f"refs/heads/{ref}",
        "GITHUB_REPOSITORY": "o/r",
        "SCRIPT": script,
    }
    assert _action_step_outputs(tmp_path, "maven-jars", "own", script, "", env) == {"save": saved}


_RUNTIME_WHEELS = "./.github/actions/python-runtime-wheels"
_WHEEL_PINS = "provisa/runtime_deps/python_runtime_wheels.py"
_WHEEL_BUILDER = "packaging/python-runtime/build_wheels.py"


@pytest.mark.parametrize(
    "ref, mains, saved",
    [
        ("main", {}, "true"),
        ("fix/x", {_WHEEL_PINS: "ours", _WHEEL_BUILDER: "ours"}, "false"),
        ("fix/x", {_WHEEL_PINS: "another", _WHEEL_BUILDER: "ours"}, "true"),
        ("fix/x", {_WHEEL_PINS: "ours", _WHEEL_BUILDER: "another"}, "true"),
    ],
    ids=["main", "branch-with-mains-files", "branch-with-its-own-pins", "its-own-builder"],
)
def test_a_branch_saves_the_runtime_wheels_only_when_what_they_are_built_from_differs_from_mains(
    tmp_path, ref, mains, saved
):
    """2026-12-14: main held no entry, and eleven branches each held the same 181 MB in the 10 GB
    store, which evicts what was used longest ago."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "git").write_text(
        f'#!/bin/sh\ncase "$*" in "rev-parse HEAD:{_WHEEL_PINS}"|"rev-parse HEAD:{_WHEEL_BUILDER}") '
        "echo ours ;; *) exit 1 ;; esac\n"
    )
    # `gh` lists main's directory through the step's own jq filter; on main it refuses every call.
    cases = []
    for number, (path, sha) in enumerate(mains.items()):
        listing = tmp_path / f"listing-{number}.json"
        listing.write_text(json.dumps([{"path": "other", "sha": "0"}, {"path": path, "sha": sha}]))
        url = f"repos/o/r/contents/{path.rpartition('/')[0]}?ref=main"
        cases.append(f'"api {url} --jq") jq -r "$4" \'{listing}\' ;;')
    (tools / "gh").write_text(
        f'#!/bin/sh\ncase "$1 $2 $3" in {" ".join(cases)} *) exit 1 ;; esac\n'
    )
    for tool in tools.iterdir():
        tool.chmod(0o755)
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "GITHUB_REF": f"refs/heads/{ref}",
        "GITHUB_REPOSITORY": "o/r",
    }
    outputs = _action_step_outputs(tmp_path, "python-runtime-wheels", "own", _WHEEL_PINS, "", env)
    assert outputs == {"save": saved}


def test_main_keeps_the_runtime_wheels_every_branch_restores():
    """The workflow that holds the other shared entries in main's cache holds the wheels beside
    them: built when an input of the build changes, restored every hour. A ref saves them only when
    its own step says so."""
    action = yaml.safe_load((REPO / ".github/actions/python-runtime-wheels/action.yml").read_text())
    steps = action["runs"]["steps"]
    [restore] = [s for s in steps if s.get("uses") == "actions/cache/restore@v4"]
    [save] = [s for s in steps if s.get("uses") == "actions/cache/save@v4"]
    [own] = [s for s in steps if s.get("id") == "own"]
    miss = "steps.restore.outputs.cache-hit != 'true'"
    assert own["if"] == miss and save["if"] == "steps.own.outputs.save == 'true'"
    assert save["with"] == restore["with"]
    built_from = set(re.findall(r"'([^']+)'", restore["with"]["key"]))
    assert built_from == {_WHEEL_PINS, _WHEEL_BUILDER} == set(own["run"].split()[1:])
    doc = yaml.safe_load((REPO / ".github/workflows/pgwire-bundle-cache.yml").read_text())
    assert {".github/actions/python-runtime-wheels/**", *built_from} <= set(
        doc[True]["push"]["paths"]
    )
    kept = [
        s for job in doc["jobs"].values() for s in job["steps"] if s.get("uses") == _RUNTIME_WHEELS
    ]
    assert len(kept) == 1


_ZAYCHIK_ACTION = "./.github/actions/zaychik-image"


def _zaychik_phases(body: dict) -> list[str]:
    """The zaychik-image phases a job runs: its own action steps, or `restore` for a call of the
    lane workflow with zaychik-image switched on."""
    if body.get("uses") == _LANE_WORKFLOW:
        return ["restore"] if (body.get("with") or {}).get("zaychik-image", False) else []
    return [
        (s.get("with") or {}).get("phase")
        for s in body.get("steps") or []
        if s.get("uses") == _ZAYCHIK_ACTION
    ]


def test_every_zaychik_restore_waits_for_the_one_job_that_primed_the_image():
    """Runs 45030691606, 45030697705, 45030636599: lanes failed at "Restore the zaychik image" on
    a cache miss. A restore loads the run's artifact, which exists only once a job of the same run
    primed it, so every restoring job waits for that job. One job per run
    primes it: the artifact's name is the run's, and a second upload under it is a 409."""
    restoring = []
    for path in WORKFLOWS:
        if path.name == "lane.yml":
            continue  # the callee: each caller's job is checked where it calls it
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        primers = {j for j, body in jobs.items() if "prime" in _zaychik_phases(body)}
        assert len(primers) <= 1, f"{path.name}: zaychik-image primed by {sorted(primers)}"
        for job, body in jobs.items():
            phases = _zaychik_phases(body)
            assert set(phases) <= {"prime", "restore", "keep"}, f"{path.name}:{job}: {phases}"
            assert phases.count("prime") <= 1, f"{path.name}:{job}: {phases}"
            if "restore" in phases and "prime" not in phases:
                restoring.append(f"{path.name}:{job}")
                assert _needed(jobs, job) & primers, (
                    f"{path.name}:{job} restores the zaychik image without waiting for a job "
                    f"that primes it (primers here: {sorted(primers)})"
                )
    assert restoring, "no job restores the zaychik image"


def test_mains_zaychik_image_is_in_the_registry_before_a_branch_or_a_release_asks():
    """Run 45044138083: a branch's priming job found no image it could read and built zaychik/ by
    Maven, which Maven Central refused with a 429; run 51543637352 (release 521's tag) did the
    same. A workflow on main has the image in the registry whenever zaychik/ or the action changes,
    for both platforms a release ships. A registry tag is not evicted: nothing refreshes it."""
    doc = yaml.safe_load((REPO / ".github" / "workflows" / "zaychik-image.yml").read_text())
    on = doc[True]
    assert on["push"]["branches"] == ["main"]
    assert {"zaychik/**", ".github/actions/zaychik-image/**"} <= set(on["push"]["paths"])
    assert "workflow_dispatch" in on and "schedule" not in on
    (job,) = doc["jobs"].values()
    # For the registry alone: the run's artifact is only a priming job's.
    assert _zaychik_phases(job) == ["keep"]
    assert job["runs-on"] == "${{ matrix.runner }}"
    release = yaml.safe_load((REPO / ".github" / "workflows" / "release-prebuilt.yml").read_text())
    shipped = {b["runs-on"] for b in release["jobs"].values() if _zaychik_phases(b)}
    assert set(job["strategy"]["matrix"]["runner"]) == shipped
    assert shipped == {"ubuntu-latest", "ubuntu-24.04-arm"}


def test_the_jobs_that_get_the_zaychik_image_push_an_absent_one():
    """The first run to need a content the registry has none of pushes it, so no later one builds
    it. Three workflows are given no token that pushes, and build an absent image without pushing,
    as a fork does: ci-leaf-check.yml reads no secret by design (its header), the secrets the
    integration lanes are passed are a fixed set, and only a warehouse leg of
    conformance-functions.yml reads a secret (test_conformance_function_support.py)."""
    tokenless = {"ci-leaf-check.yml", "conformance-functions.yml", "integration-suite-lanes.yml"}
    seen = set()
    for path in WORKFLOWS:
        for job, body in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            for step in body.get("steps") or []:
                given = step.get("with") or {}
                if step.get("uses") != _ZAYCHIK_ACTION or given["phase"] == "restore":
                    continue
                seen.add(path.name)
                want = None if path.name in tokenless else "${{ secrets.GHCR }}"
                assert given.get("push-token") == want, f"{path.name}:{job}"
                # A dry run fills the registry for the release it rehearses.
                assert "publish" not in str(step.get("if", "")), f"{path.name}:{job}"
    assert tokenless | {"release-prebuilt.yml", "release-publish.yml", "zaychik-image.yml"} <= seen
    legs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    assert legs["prebuilt"]["secrets"]["GHCR"] == "${{ secrets.GHCR }}"


_ZAYCHIK_REPOSITORY = "ghcr.io/simpleishard-llc/provisa-zaychik"


def _zaychik_checkout(root: Path, dockerfile: str) -> str:
    """A repository holding a zaychik/, the action's script and the check it runs; answers the git
    tree of its zaychik/."""

    def git(*args: str) -> str:
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(
            ["git", "-C", str(root), *ident, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    for name in (".github/actions/zaychik-image/image.sh", "scripts/ci/published_image.sh"):
        (root / name).parent.mkdir(parents=True)
        (root / name).write_bytes((REPO / name).read_bytes())
        (root / name).chmod(0o755)
    (root / "zaychik").mkdir()
    (root / "zaychik/Dockerfile").write_text(dockerfile)
    git("init", "-q")
    git("add", ".")
    git("-c", "core.hooksPath=/dev/null", "commit", "-qm", "x")
    return git("rev-parse", "HEAD:zaychik")


def _run_zaychik_image(root: Path, *, inspect: str, arch: str = "amd64", token: str = "t0k"):
    """The action's script with a `docker` that records its calls; ``inspect`` is what the registry
    answers when asked for the tag. Returns the finished process and docker's calls."""
    calls = root / "calls"
    docker = root / "bin/docker"
    docker.parent.mkdir()
    docker.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{calls}"\n'
        'case "$1" in\n'
        f"version) echo {arch} ;;\n"
        f"buildx) {inspect} ;;\n"
        f'login) cat > "{root}/token" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    done = subprocess.run(
        [str(root / ".github/actions/zaychik-image/image.sh"), "zaychik:latest"],
        cwd=root,
        env={
            "PATH": f"{docker.parent}:{os.environ['PATH']}",
            "PUSH_TOKEN": token,
            "GITHUB_ACTOR": "someone",
        },
        capture_output=True,
        text=True,
    )
    asked = [c for c in calls.read_text().splitlines() if not c.startswith(("version", "buildx"))]
    return done, asked


_PRESENT = "echo '\"sha256:abc\"'"
_ABSENT = 'echo "ERROR: $4: not found" >&2; exit 1'


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_the_zaychik_image_is_built_only_when_its_content_has_no_tag(tmp_path, arch):
    """Run 51543637352: release 521's tag built an unchanged zaychik/ from a cold cache and Maven
    Central answered 429. A content the registry holds is pulled, never built."""
    tree = _zaychik_checkout(tmp_path, "FROM a\n")
    ref = f"{_ZAYCHIK_REPOSITORY}:src-{tree}-{arch}"
    done, asked = _run_zaychik_image(tmp_path, inspect=_PRESENT, arch=arch)
    assert done.returncode == 0, done.stderr
    assert asked == [f"pull --platform linux/{arch} {ref}", f"tag {ref} zaychik:latest"]


def test_an_absent_zaychik_image_is_built_and_pushed_under_its_contents_tag(tmp_path):
    tree = _zaychik_checkout(tmp_path, "FROM a\n")
    ref = f"{_ZAYCHIK_REPOSITORY}:src-{tree}-amd64"
    done, asked = _run_zaychik_image(tmp_path, inspect=_ABSENT)
    assert done.returncode == 0, done.stderr
    build, *rest = asked
    assert build.startswith("build --platform linux/amd64 ") and f" -t {ref} " in build
    assert build.endswith("/zaychik")
    assert rest == [
        "login ghcr.io -u someone --password-stdin",
        f"push {ref}",
        f"tag {ref} zaychik:latest",
    ]
    assert (tmp_path / "token").read_text() == "t0k"
    assert "t0k" not in done.stdout + done.stderr


def test_a_run_with_no_push_rights_builds_the_zaychik_image_and_does_not_push(tmp_path):
    tree = _zaychik_checkout(tmp_path, "FROM a\n")
    done, asked = _run_zaychik_image(tmp_path, inspect=_ABSENT, token="")
    assert done.returncode == 0, done.stderr
    assert [c.split()[0] for c in asked] == ["build", "tag"]
    assert asked[-1] == f"tag {_ZAYCHIK_REPOSITORY}:src-{tree}-amd64 zaychik:latest"


def test_a_registry_that_does_not_answer_builds_no_zaychik_image(tmp_path):
    """An unreachable registry is not an absent tag: a build then would ask Maven Central for an
    image the registry may hold."""
    _zaychik_checkout(tmp_path, "FROM a\n")
    done, asked = _run_zaychik_image(tmp_path, inspect='echo "503 unavailable" >&2; exit 1')
    assert done.returncode != 0
    assert "did not say whether the tag exists" in done.stderr
    assert asked == []


def test_a_platform_no_release_ships_gets_no_zaychik_image(tmp_path):
    _zaychik_checkout(tmp_path, "FROM a\n")
    done, asked = _run_zaychik_image(tmp_path, inspect=_ABSENT, arch="riscv64")
    assert done.returncode != 0 and "riscv64" in done.stderr
    assert asked == []


def test_a_branch_asks_for_mains_zaychik_image_unless_its_source_differs(tmp_path):
    """Run 48974297889: a new branch with main's zaychik/ built it again and Maven Central refused
    it. The tag is made of the content alone, so a branch with main's zaychik/ asks for main's
    image and one with its own asks for another."""
    trees = {}
    for name, dockerfile in (("main", "FROM a\n"), ("same", "FROM a\n"), ("own", "FROM b\n")):
        (tmp_path / name).mkdir()
        _zaychik_checkout(tmp_path / name, dockerfile)
        done, asked = _run_zaychik_image(tmp_path / name, inspect=_PRESENT)
        assert done.returncode == 0, done.stderr
        trees[name] = asked[0]
    assert trees["same"] == trees["main"] != trees["own"]


def test_a_zaychik_restore_is_answered_by_the_runs_artifact():
    """The priming job uploads the image as the run's artifact whether it was pulled or built; a
    restore downloads it, and fails by name when the run has none. A run that could not push (a
    fork) hands its lanes the image the same way."""
    steps = yaml.safe_load(
        (REPO / ".github" / "actions" / "zaychik-image" / "action.yml").read_text()
    )["runs"]["steps"]
    names = [s.get("name") for s in steps]
    down = steps[names.index("Download the run's zaychik image")]
    up = steps[names.index("Upload the run's zaychik image")]
    assert down["uses"].startswith("actions/download-artifact")
    assert up["uses"].startswith("actions/upload-artifact")
    assert down["with"]["name"] == up["with"]["name"]
    assert down["if"] == "inputs.phase == 'restore'"
    assert up["if"] == "inputs.phase == 'prime'"
    assert up["with"]["if-no-files-found"] == "error"
    got = names.index("Pull the zaychik image, or build and push it when absent")
    assert got < names.index("Upload the run's zaychik image")
    assert names.index("Download the run's zaychik image") < names.index("Load the zaychik image")


def test_the_lane_workflow_restores_the_plugins_before_its_lane_and_saves_none():
    steps = yaml.safe_load((REPO / ".github" / "workflows" / "lane.yml").read_text())["jobs"][
        "lane"
    ]["steps"]
    names = [s.get("name") for s in steps]
    restore = steps[names.index("Restore Trino plugins")]
    assert restore["uses"] == _PLUGINS_ACTION and restore["with"] == {"phase": "restore"}
    assert names.index("Restore Trino plugins") < names.index("Run lane")
    assert [s for s in steps if s.get("uses") == _PLUGINS_ACTION] == [restore]


def test_the_nixos_installer_has_the_plugin_jars_its_trino_mounts():
    """Run 45655242557: install.sh on the `ci` guest starts the compose stack from the checkout the
    guest copied at boot, and docker-compose.core.yml mounts trino/plugins/<name> into Trino. The
    jars are not in git, so each mount was an empty directory, Trino refused it and never became
    healthy. The installer job restores them before the guest boots, and the priming job runs on
    every dispatch, not only when container lanes are asked for."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    steps = jobs["installer"]["steps"]
    names = [s.get("name") for s in steps]
    restore = steps[names.index("Restore Trino plugins")]
    assert restore["uses"] == _PLUGINS_ACTION and restore["with"] == {"phase": "restore"}
    boot = next(i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/nixos-vm")
    assert names.index("Restore Trino plugins") < boot
    assert "trino-plugins" in _needed(jobs, "installer")
    assert "if" not in jobs["trino-plugins"]


@pytest.mark.parametrize(
    ("job", "flake_dir"),
    [("flake-run", "packaging/nixos/this-commit"), ("flake-module", "packaging/nixos/host")],
)
def test_the_nixos_flake_legs_run_the_appimage_this_commit_builds(job, flake_dir):
    """The `nix run` and module legs ran package.nix's pinned release, which lacked this commit's
    fixes, so they tested the past. Each now waits for appimage-build and puts its artifact in the
    flake directory its VM or `nix run` reads by path, before the guest boots."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    upload = next(
        s for s in jobs["appimage-build"]["steps"] if s.get("uses") == "actions/upload-artifact@v4"
    )
    assert "appimage-build" in _needed(jobs, job)
    steps = jobs[job]["steps"]
    [download] = [i for i, s in enumerate(steps) if s.get("uses") == "actions/download-artifact@v4"]
    assert steps[download]["with"] == {"name": upload["with"]["name"], "path": flake_dir}
    assert upload["with"]["path"].endswith("/Provisa.AppImage")
    boot = next(i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/nixos-vm")
    assert download < boot
    assert f"/{flake_dir}/Provisa.AppImage" in (REPO / ".gitignore").read_text()


def test_the_nixos_flake_job_still_fetches_the_pinned_release():
    """Users' flakes run the pinned release. The flake job builds the importing host, whose
    service's package is the pinned release asset fetched against its hash; it takes no built
    AppImage."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    assert "appimage-build" not in _needed(jobs, "flake")
    assert all(s.get("uses") != "actions/download-artifact@v4" for s in jobs["flake"]["steps"])
    assert any(
        "nixosConfigurations.host.config.system.build.toplevel" in (s.get("run") or "")
        for s in jobs["flake"]["steps"]
    )


def test_no_workflow_fetches_the_conftest_plugin_jars_outside_the_action():
    """The jars come from the action's one fetch per pin; a workflow step of its own that ran the
    fetch would be a second, uncached path to Maven Central."""
    for where, step in _steps():
        assert "trino_plugins.py fetch" not in (step.get("run") or ""), where


def test_nothing_in_ci_names_the_plugin_jars_maven_location_but_the_pin():
    """Maven Central is reached for the plugin jars from one place, tests/trino_plugins.py, run by
    the action's priming job. The UI Trino and swap lanes' stack script and the release's plugin
    job each fetched the jars with curl of their own, once per job and run, outside the cache
    and the checksums."""
    from tests import trino_plugins

    maven = trino_plugins._TRINO_PLUGIN_MAVEN
    sources = [
        *WORKFLOWS,
        *(REPO / ".github" / "actions").rglob("*.y*ml"),
        *(REPO / "scripts" / "ci").rglob("*"),
    ]
    named = [
        str(p.relative_to(REPO))
        for p in sources
        if p.is_file() and p.suffix in {".yml", ".yaml", ".sh", ".py"} and maven in p.read_text()
    ]
    assert named == []


def test_the_release_builds_both_sdks_and_attaches_them_to_the_draft():
    """REQ-1984: each SDK is built in the packages leg (a dry run builds both), stamped with the
    release's version, and attached to the draft release. The Python SDK is kept in the run on a
    release too, for the orchestrator's PyPI upload (maintainer 2026-12-01); nothing goes to npm.
    A dry run keeps the TypeScript SDK in the run instead of attaching it."""
    legs = dict(_release_legs().values())
    jobs = legs["release-packages.yml"]["jobs"]
    py, ts = jobs["build-sdk-python"], jobs["build-sdk-typescript"]
    assert "needs.metadata.outputs.py_version" in str(py)
    assert "needs.metadata.outputs.npm_version" in str(ts)
    for job, artifact, files in (
        (py, "sdk-python-dist", ("provisa_sdk-*.whl", "provisa_sdk-*.tar.gz")),
        (ts, "sdk-typescript-dist", ("provisa-sdk-*.tgz",)),
    ):
        uploads = [s for s in job["steps"] if "upload-artifact" in s.get("uses", "")]
        if artifact == "sdk-python-dist":
            # Beside its recorded SHA-256, which publish-pypi checks it against (REQ-1989).
            assert [s["with"]["name"] for s in uploads] == [f"{artifact}-sha256", artifact]
            assert all("if" not in upload for upload in uploads)
            assert artifact in str(yaml.safe_load(_RELEASE.read_text())["jobs"]["publish-pypi"])
        else:
            assert [s["with"]["name"] for s in uploads] == [artifact]
            assert uploads[0]["if"] == "${{ !inputs.publish }}"
        assert not _LEAVES_THE_RUN.search("\n".join(str(s.get("run", "")) for s in job["steps"]))
        [attach] = [s for s in job["steps"] if "attach-release-assets" in str(s.get("uses", ""))]
        assert attach["if"] == "inputs.publish"
        for pattern in files:
            assert pattern in attach["with"]["files"], pattern
    orchestrator = yaml.safe_load(_RELEASE.read_text())["jobs"]
    assert not any("npm" in job for job in orchestrator)


def test_the_release_builds_provisa_pyspark_and_publishes_it_to_pypi_like_duckdb_ext():
    """REQ-2270: provisa-pyspark goes to PyPI as provisa-duckdb-ext does (maintainer 2026-12-01:
    `pip install` pulls only from PyPI). The packages leg builds its wheel and sdist at the
    release's version, attaches both to the draft and keeps them in the run, where the
    orchestrator's publish-pypi reads them; the undraft requires both."""
    legs = dict(_release_legs().values())
    job = legs["release-packages.yml"]["jobs"]["build-provisa-pyspark"]
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "needs.metadata.outputs.py_version" in runs and "provisa-pyspark/pyproject.toml" in runs
    assert "uv build provisa-pyspark/" in runs
    assert "tests/unit/test_provisa_pyspark.py" in runs
    assert not _LEAVES_THE_RUN.search(runs)
    assert "pypi" not in runs.lower() and "twine" not in runs
    uploads = [s for s in job["steps"] if "upload-artifact" in s.get("uses", "")]
    # Beside its recorded SHA-256, which publish-pypi checks it against (REQ-1989).
    assert [s["with"]["name"] for s in uploads] == [
        "provisa-pyspark-dist-sha256",
        "provisa-pyspark-dist",
    ]
    assert all("if" not in upload for upload in uploads)
    publish_pypi = yaml.safe_load(_RELEASE.read_text())["jobs"]["publish-pypi"]
    [download] = [
        s for s in publish_pypi["steps"] if s.get("uses") == "actions/download-artifact@v4"
    ]
    pattern = str(download["with"]["pattern"])
    assert "provisa-pyspark-dist" in pattern and "provisa-duckdb-ext-wheels" in pattern
    [attach] = [s for s in job["steps"] if "attach-release-assets" in str(s.get("uses", ""))]
    assert attach["if"] == "inputs.publish"
    for pattern in ("provisa_pyspark-*.whl", "provisa_pyspark-*.tar.gz"):
        assert pattern in attach["with"]["files"], pattern
    assert "id-token" not in job["permissions"]

    publish = legs["release-publish.yml"]["jobs"]["publish-release"]
    [verify] = [s for s in publish["steps"] if s["name"].startswith("Publish release")]
    required = verify["env"]["REQUIRED"].splitlines()
    py = "${{ needs.metadata.outputs.py_version }}"
    assert f"provisa_pyspark-{py}-py3-none-any.whl" in [r.strip() for r in required]
    assert f"provisa_pyspark-{py}.tar.gz" in [r.strip() for r in required]


def test_the_release_builds_the_vscode_extension_and_attaches_the_vsix_to_the_draft():
    """REQ-2112 (amended 2026-11-22): the VS Code extension is packaged in the packages leg,
    stamped with the release's version, and attached to the draft release as a .vsix; a dry run
    keeps it in the run instead. The undraft requires it."""
    legs = dict(_release_legs().values())
    job = legs["release-packages.yml"]["jobs"]["build-vscode-extension"]
    run = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "cd provisa-vscode" in run and "npm run package" in run
    assert "needs.metadata.outputs.npm_version" in run
    assert not _LEAVES_THE_RUN.search(run)
    uploads = [s for s in job["steps"] if "upload-artifact" in s.get("uses", "")]
    assert [s["with"]["name"] for s in uploads] == ["vscode-extension-vsix"]
    assert uploads[0]["if"] == "${{ !inputs.publish }}"
    assert uploads[0]["with"]["if-no-files-found"] == "error"
    [attach] = [s for s in job["steps"] if "attach-release-assets" in str(s.get("uses", ""))]
    assert attach["if"] == "inputs.publish"
    assert attach["with"]["files"] == "provisa-vscode/provisa-*.vsix"
    publish = (REPO / ".github" / "workflows" / "release-publish.yml").read_text()
    assert "provisa-${{ needs.metadata.outputs.npm_version }}.vsix" in publish
    package = json.loads((REPO / "provisa-vscode" / "package.json").read_text())
    assert "@vscode/vsce" in package["scripts"]["package"]
    assert " package " in f"{package['scripts']['package']} "


def test_no_workflow_publishes_the_vscode_extension_to_a_marketplace():
    """REQ-2112 (amended 2026-11-22): no public registry, the Marketplace included, until the
    maintainer changes channels: no workflow runs vsce or ovsx publish or holds a Marketplace
    token, and the extension's own scripts publish nothing."""
    marketplace = re.compile(
        r"\b(vsce|ovsx)\b.*\bpublish\b|VSCE_PAT|OVSX_PAT|open-vsx\.org|marketplace\.visualstudio\.com"
    )
    for path in sorted((REPO / ".github").rglob("*.yml")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            assert not marketplace.search(line), f"{path.name}:{n}: {line.strip()}"
    package = json.loads((REPO / "provisa-vscode" / "package.json").read_text())
    for name, script in package["scripts"].items():
        assert not marketplace.search(script) and "publish" not in name, name


def test_no_workflow_publishes_to_npm():
    """Every package ships as a GitHub release asset only (maintainer 2026-11-21)."""
    for path in sorted((REPO / ".github").rglob("*.yml")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            assert not re.search(r"\bnpm publish\b|registry\.npmjs\.org", line), (
                f"{path.name}:{n}: {line.strip()}"
            )


def _metadata_outputs(tag: str) -> dict[str, str]:
    """Runs the metadata action's own script for `tag` and returns what it writes."""
    import subprocess
    import tempfile

    action = yaml.safe_load(
        (REPO / ".github" / "actions" / "release-metadata" / "action.yml").read_text()
    )
    [step] = [s for s in action["runs"]["steps"] if s.get("id") == "meta"]
    with tempfile.NamedTemporaryFile("r+", suffix=".out") as out:
        subprocess.run(  # noqa: S603 -- the repository's own script, on a made-up tag
            ["bash", "-c", step["run"]],
            env={"VERSION": tag, "GITHUB_OUTPUT": out.name, "PATH": os.environ["PATH"]},
            check=True,
        )
        out.seek(0)
        return dict(line.rstrip("\n").split("=", 1) for line in out if "=" in line)


@pytest.mark.parametrize(
    ("tag", "pypi", "npm"),
    [
        ("v0.1.0-alpha.481", "0.1.0a481", "0.1.0-alpha.481"),
        ("v0.2.0-beta.3", "0.2.0b3", "0.2.0-beta.3"),
        ("v1.0.0-rc.12", "1.0.0rc12", "1.0.0-rc.12"),
        ("v1.2.3", "1.2.3", "1.2.3"),
    ],
)
def test_the_sdk_versions_map_from_the_release_tag(tag, pypi, npm):
    """REQ-1984: PyPI takes the PEP 440 form, npm the tag as semver."""
    got = _metadata_outputs(tag)
    assert got["py_version"] == pypi
    assert got["npm_version"] == npm


def test_no_job_uploads_a_second_artifact_under_a_name_its_priming_action_uploads():
    """The trino-plugins and zaychik-image actions' prime phase uploads the run's artifact
    (`trino-plugins`, `zaychik-image`). release-prebuilt.yml's download-plugins job also uploaded
    `trino-plugins` itself after priming; a second upload under one name in a run is a 409."""
    for path in WORKFLOWS:
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        for job, body in jobs.items():
            steps = body.get("steps") or []
            taken = {_primed_upload(s) for s in steps} - {None}
            for s in steps:
                if str(s.get("uses", "")).startswith("actions/upload-artifact"):
                    name = (s.get("with") or {}).get("name")
                    assert name not in taken, (
                        f"{path.name}:{job} uploads {name!r}, which its priming action uploads"
                    )


# --- the nightly on main and the release-ready summary (REQ-1989, amended 2026-11-22) ------------

_NIGHTLY_MAIN = REPO / ".github" / "workflows" / "nightly-main.yml"
_RELEASE_READY = REPO / ".github" / "workflows" / "release-ready.yml"
_NIGHTLY_LANE_NAMES = {"unit", "lint", "requirements", "integration", "e2e", "packaging"}


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _code(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_the_nightly_on_main_runs_every_night_on_main_only():
    workflow = yaml.safe_load(_NIGHTLY_MAIN.read_text())
    assert [entry["cron"] for entry in workflow[True]["schedule"]] == ["0 5 * * *"]
    assert "workflow_dispatch" in workflow[True] and "push" not in workflow[True]
    assert workflow["permissions"] == {"contents": "write", "actions": "write"}
    assert workflow["concurrency"] == {"group": "nightly-main", "cancel-in-progress": False}
    jobs = workflow["jobs"]
    assert set(jobs) == {
        "start",
        "coverage-map-plan",
        "coverage-map-rust-toolchain",
        "coverage-map-shard",
        "coverage-map",
    }
    assert jobs["start"]["if"] == "github.ref == 'refs/heads/main'"
    # The map builds on whatever ref runs it: the night's commit, or a branch dispatched to try it.
    assert all("github.ref" not in str(jobs[name].get("if", "")) for name in set(jobs) - {"start"})


# --- the unit coverage map (nightly-main.yml coverage-map jobs, scripts/ci/unit_coverage_map.py) --


def _coverage_map_script():
    spec = importlib.util.spec_from_file_location(
        "unit_coverage_map", REPO / "scripts" / "ci" / "unit_coverage_map.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _step_running(steps: list[dict], text: str) -> dict:
    (step,) = [s for s in steps if text in str(s.get("run", ""))]
    return step


def test_the_nightly_runs_the_unit_suite_with_coverage_per_test_in_the_unit_shards():
    jobs = yaml.safe_load(_NIGHTLY_MAIN.read_text())["jobs"]
    unit = _workflow_jobs("unit-tests.yml")
    shard = jobs["coverage-map-shard"]
    # The same split as Unit Tests: its shard list, its seconds, its plugin, -n auto as there.
    assert shard["strategy"]["matrix"]["shard"] == unit["shard"]["strategy"]["matrix"]["shard"]
    assert shard["needs"] == ["coverage-map-plan", "coverage-map-rust-toolchain"]
    plan_run = _step_running(jobs["coverage-map-plan"]["steps"], "unit_seconds.sh")["run"]
    assert plan_run == _step_running(unit["plan"]["steps"], "unit_seconds.sh")["run"]
    tests = _step_running(shard["steps"], "pytest")
    run = " ".join(tests["run"].split())
    assert "pytest -p unit_shard -p coverage_map_plugin tests/unit " in run and "-n auto" in run
    assert "--cov=provisa" in run and "--cov-context=test" in run and "--no-cov" not in run
    assert tests["env"]["PROVISA_UNIT_SHARD"] == "${{ matrix.shard }}/${{ strategy.job-total }}"
    # A failing test fails the shard, and what ran still becomes the shard's part of the map.
    part = _step_running(shard["steps"], "unit_coverage_map.py shard .coverage")
    assert part["if"] == "${{ !cancelled() }}"
    (upload,) = [s for s in shard["steps"] if str(s.get("uses", "")).startswith("actions/upload-")]
    assert upload["if"] == "${{ !cancelled() }}"
    assert upload["with"]["name"] == "coverage-map-part-${{ matrix.shard }}"


def _import_coverage_map_plugin(core: str | None) -> subprocess.CompletedProcess:
    """Import the plugin in its own interpreter: it changes coverage.py's Collector for good."""
    env = {k: v for k, v in os.environ.items() if k != "COVERAGE_CORE"}
    env["PYTHONPATH"] = str(REPO / "scripts" / "ci")
    if core is not None:
        env["COVERAGE_CORE"] = core
    code = (
        "import threading, coverage_map_plugin\n"
        "from coverage.collector import Collector\n"
        "lock = threading.Lock(); lock.acquire()\n"
        "class C: data_lock = lock\n"
        "Collector.lock_data(C())  # a held lock would block here\n"
        "print('no lock taken')\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )


def test_the_map_run_drops_coverages_data_lock_for_the_c_tracer():
    ran = _import_coverage_map_plugin(None)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "no lock taken"


def test_the_map_run_refuses_a_coverage_core_other_than_the_c_tracer():
    ran = _import_coverage_map_plugin("pytrace")
    assert ran.returncode != 0
    assert "the data lock is dropped only for the C tracer" in ran.stderr


def test_the_map_run_scales_every_timeout_by_four_so_a_timeout_still_names_a_hang(tmp_path):
    (tmp_path / "test_limits.py").write_text(
        "import time, pytest\n"
        "@pytest.mark.timeout(1)\n"
        "def test_mark_crossed_once_passes():\n"
        "    time.sleep(2)\n"
        "@pytest.mark.timeout(1)\n"
        "def test_mark_hang_still_fails():\n"
        "    time.sleep(8)\n"
        "def test_option_crossed_once_passes():\n"
        "    time.sleep(2)\n"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("COVERAGE_CORE", "PYTEST_ADDOPTS")}
    env["PYTHONPATH"] = str(REPO / "scripts" / "ci")
    ran = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "coverage_map_plugin",
            "-p",
            "no:cacheprovider",
            "--timeout=1",
            "-o",
            "faulthandler_timeout=0",
            "-q",
            "-rA",
            str(tmp_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )
    out = ran.stdout
    assert "PASSED test_limits.py::test_mark_crossed_once_passes" in out, out
    assert "PASSED test_limits.py::test_option_crossed_once_passes" in out, out
    assert "FAILED test_limits.py::test_mark_hang_still_fails" in out and "Timeout" in out, out


def test_the_unit_tests_run_takes_no_coverage():
    unit = _workflow_jobs("unit-tests.yml")
    run = _step_running(unit["shard"]["steps"], "pytest")["run"]
    assert "--no-cov" in run and "--cov-context" not in run


def test_the_nightly_publishes_the_unit_coverage_map_with_the_commit_it_was_built_at():
    publish = yaml.safe_load(_NIGHTLY_MAIN.read_text())["jobs"]["coverage-map"]
    assert publish["needs"] == "coverage-map-shard" and publish["if"] == "${{ !cancelled() }}"
    download = next(s for s in publish["steps"] if "download-artifact" in str(s.get("uses", "")))
    assert download["with"]["pattern"] == "coverage-map-part-*"
    merge = _step_running(publish["steps"], "unit_coverage_map.py merge")
    assert merge["env"]["SHA"] == "${{ github.sha }}"
    assert 'merge "$SHA" unit-coverage-map.json parts/*/coverage-map-part.json' in merge["run"]
    upload = next(s for s in publish["steps"] if "upload-artifact" in str(s.get("uses", "")))
    assert upload["with"] == {
        "name": "unit-coverage-map",
        "path": "unit-coverage-map.json",
        "if-no-files-found": "error",
    }


def _coverage_data(tmp_path: Path, lines: dict[str, dict[str, list[int]]]) -> Path:
    """A coverage data file: {context: {absolute file: [line numbers]}}."""
    from coverage import CoverageData

    path = tmp_path / ".coverage"
    data = CoverageData(basename=str(path))
    for context, files in lines.items():
        data.set_context(context)
        data.add_lines(files)
    data.write()
    return path


def test_a_shards_part_maps_each_provisa_file_to_the_test_files_that_ran_a_line(tmp_path):
    cmap = _coverage_map_script()
    root = tmp_path / "repo"
    translator = str(root / "provisa" / "gql" / "translator.py")
    secrets = str(root / "provisa" / "core" / "secrets_store.py")
    helper = str(root / "tests" / "unit" / "helpers.py")
    data = _coverage_data(
        tmp_path,
        {
            # Module import at collection runs under no test: attributed to none.
            "": {translator: [1, 2], secrets: [1]},
            "tests/unit/test_gql.py::TestT::test_a[x]|run": {translator: [10], helper: [3]},
            "tests/unit/test_gql.py::test_b|setup": {translator: [11]},
            "tests/unit/test_secrets.py::test_c|run": {translator: [12], secrets: [5]},
        },
    )
    assert cmap.shard_map(data, root) == {
        "provisa/gql/translator.py": ["tests/unit/test_gql.py", "tests/unit/test_secrets.py"],
        "provisa/core/secrets_store.py": ["tests/unit/test_secrets.py"],
    }


def test_the_map_merges_the_shards_parts_and_names_its_commit():
    cmap = _coverage_map_script()
    parts = [
        {"provisa/a.py": ["tests/unit/test_1.py"], "provisa/b.py": ["tests/unit/test_2.py"]},
        {"provisa/a.py": ["tests/unit/test_3.py", "tests/unit/test_1.py"]},
    ]
    assert cmap.merge("abc123", parts) == {
        "sha": "abc123",
        "files": {
            "provisa/a.py": ["tests/unit/test_1.py", "tests/unit/test_3.py"],
            "provisa/b.py": ["tests/unit/test_2.py"],
        },
    }


def test_a_shard_with_no_provisa_line_under_a_test_fails_by_name(tmp_path, capsys):
    cmap = _coverage_map_script()
    data = _coverage_data(tmp_path, {"": {str(cmap.REPO / "provisa" / "x.py"): [1]}})
    assert cmap.main(["shard", str(data), str(tmp_path / "part.json")]) == 1
    assert "no provisa line ran under a test context" in capsys.readouterr().err
    assert not (tmp_path / "part.json").exists()


def test_the_nightly_pins_main_numbers_the_dry_run_and_starts_the_lanes_in_that_order():
    workflow = yaml.safe_load(_NIGHTLY_MAIN.read_text())
    steps = workflow["jobs"]["start"]["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[0]["with"] == {"fetch-depth": 0}
    runs = [str(s.get("run", "")) for s in steps]
    version = next(i for i, r in enumerate(runs) if "release_nightly.py --next" in r)
    pin = next(i for i, r in enumerate(runs) if 'HEAD:refs/heads/nightly/main"' in r)
    start = next(i for i, r in enumerate(runs) if "release_gate.py --nightly-dispatch" in r)
    assert version < pin < start
    assert steps[version]["id"] == "version"
    assert steps[start]["env"]["VERSION"] == "${{ steps.version.outputs.version }}"
    assert '--version "$VERSION"' in runs[start]
    gate = _script("release_gate")
    assert gate.NIGHTLY_BRANCH == "nightly/main"


def test_the_nightly_includes_every_lane_and_each_packaging_leg_with_publish_false():
    gate = _script("release_gate")
    assert set(gate.NIGHTLY_LANES) == _NIGHTLY_LANE_NAMES
    assert gate.NIGHTLY_LANES["packaging"] == ("build-dmg.yml", "build-duckdb-extensions.yml")
    dispatches = {argv[3]: argv for argv in gate.nightly_dispatches("v0.1.0-alpha.9")}
    lanes = [*gate.NIGHTLY_LANES.values(), *gate.NIGHTLY_REPORTED.values()]
    every = [w for workflows in lanes for w in workflows]
    assert list(dispatches) == every
    for workflow, argv in dispatches.items():
        assert argv[:3] == ["gh", "workflow", "run"]
        assert argv[4:6] == ["--ref", "nightly/main"], workflow
        assert "publish=true" not in argv, workflow
    assert dispatches["build-dmg.yml"][6:] == [
        "-f",
        "version=v0.1.0-alpha.9",
        "-f",
        "publish=false",
    ]
    assert dispatches["build-duckdb-extensions.yml"][6:] == ["-f", "publish=false"]
    # build-dmg.yml is the whole release build: its macOS, Windows and Linux AppImage legs.
    legs = {body.get("uses") for body in yaml.safe_load(_RELEASE.read_text())["jobs"].values()}
    for leg in ("release-macos.yml", "release-windows.yml", "release-linux.yml"):
        assert f"./.github/workflows/{leg}" in legs, leg
    # Every workflow the nightly starts exists and can be dispatched.
    for workflow in every:
        triggers = yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text())[True]
        assert "workflow_dispatch" in triggers, workflow


# --- the one-script Linux install, every night (REQ-2269) ----------------------------------------

_INSTALL_LEG = REPO / ".github" / "workflows" / "release-install-host.yml"
#: The run's wheels: the local pip index job takes them, each with its recorded SHA-256 (REQ-1989,
#: amended 2026-12-08), and the install host takes them from that index.
_INSTALL_WHEELS = (
    "provisa-wheel-linux-x86_64-dist",
    "provisa-notebook-dist",
    "provisa-duckdb-ext-wheels",
)
_INSTALL_ARTIFACTS = (
    "trino-plugins",
    # REQ-2269 (amended 2026-11-26): Zaychik beside Trino, loaded from the amd64 core images.
    "core-images-amd64-tarball",
)


def _install_jobs() -> dict:
    return yaml.safe_load(_INSTALL_LEG.read_text())["jobs"]


def _install_job() -> dict:
    return _install_jobs()["install-host"]


def test_the_packaging_lane_installs_with_install_host_after_the_legs_that_build_its_assets():
    """The nightly's packaging lane (build-dmg.yml, which release-ready requires green) carries
    the install leg, given the run's version, after the legs whose artifacts it installs."""
    gate = _script("release_gate")
    assert "build-dmg.yml" in gate.NIGHTLY_LANES["packaging"]
    jobs = yaml.safe_load(_RELEASE.read_text())["jobs"]
    leg = jobs["install-host"]
    assert leg["uses"] == "./.github/workflows/release-install-host.yml"
    assert set(leg["needs"]) == {
        "prebuilt",
        "packages",
        _RELEASE_VERSION_CHECK,
        _RELEASE_LEG_INPUTS,
    }
    assert leg["with"] == {
        "version": "${{ inputs.version || github.ref_name }}",
        "run_id": f"${{{{ needs.{_RELEASE_LEG_INPUTS}.outputs.install_run }}}}",
    }
    # On a release too (REQ-1989, amended 2026-12-08): every PyPI job and the undraft wait on it.
    for job in (*_RELEASE_PYPI, "publish"):
        assert "install-host" in jobs[job]["needs"], job


def test_the_install_artifacts_are_ones_the_dry_run_uploads():
    packages = yaml.safe_load(
        (REPO / ".github" / "workflows" / "release-packages.yml").read_text()
    )["jobs"]
    wheel = [s for s in packages["build-provisa-wheel"]["steps"] if s.get("name") == "Upload dist"]
    assert wheel[0]["with"]["name"] == "provisa-wheel-${{ matrix.label }}-dist"
    labels = {m["label"] for m in packages["build-provisa-wheel"]["strategy"]["matrix"]["include"]}
    assert "linux-x86_64" in labels
    uploaded = {
        (s.get("with") or {}).get("name")
        for path in ("release-packages.yml", "build-duckdb-extensions.yml")
        for body in yaml.safe_load((REPO / ".github" / "workflows" / path).read_text())[
            "jobs"
        ].values()
        for s in body.get("steps") or []
    }
    assert {"provisa-notebook-dist", "provisa-duckdb-ext-wheels"} <= uploaded
    # trino-plugins: the plugins action's prime upload, which the tarball's own job downloads.
    prebuilt = yaml.safe_load(
        (REPO / ".github" / "workflows" / "release-prebuilt.yml").read_text()
    )["jobs"]
    downloads = [
        s["with"]["name"]
        for s in prebuilt["package-plugins"]["steps"]
        if str(s.get("uses", "")).startswith("actions/download-artifact@")
    ]
    assert downloads == ["trino-plugins"]
    # core-images-amd64-tarball: the amd64 core image assets kept in the run, on a release too.
    zipped = [
        s
        for s in prebuilt["package-core-images-amd64"]["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert [s["with"]["name"] for s in zipped] == ["core-images-amd64-tarball"]
    assert zipped[0]["with"]["path"] == "core-assets-amd64/"
    assert "if" not in zipped[0]
    for step in _install_job()["steps"]:
        if str(step.get("uses", "")).startswith("actions/download-artifact@"):
            assert step["with"].get("pattern", "{" + ",".join(_INSTALL_ARTIFACTS) + "}") == (
                "{" + ",".join(_INSTALL_ARTIFACTS) + "}"
            )
    wheels = "{" + ",".join(f"{a},{a}-sha256" for a in _INSTALL_WHEELS) + "}"
    for step in _install_jobs()["local-pip-index"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/download-artifact@"):
            assert step["with"]["pattern"] == wheels


def test_the_install_leg_runs_install_host_on_a_clean_runner_before_anything_of_provisas():
    workflow = yaml.safe_load(_INSTALL_LEG.read_text())
    job = _install_job()
    assert job["runs-on"] == "ubuntu-latest"
    assert "if" not in job
    assert "container" not in job and "services" not in job
    steps = job["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    install = next(i for i, r in enumerate(runs) if "scripts/install-host.sh" in r)
    # As a user runs it: the script itself, under sudo, for the version, from the release's files.
    assert " ".join(runs[install].split()) == (
        "sudo --preserve-env=GITHUB_TOKEN,PIP_INDEX_URL,UV_DEFAULT_INDEX,PROVISA_PGWIRE_BUNDLE_SEED scripts/install-host.sh"
        ' --version "$VERSION" --assets-dir assets'
    )
    assert steps[install]["env"]["VERSION"] == "${{ inputs.version }}"
    assert "continue-on-error" not in steps[install]
    # Nothing of Provisa's is set up on the host before the script runs.
    for step in steps[:install]:
        uses = str(step.get("uses", ""))
        assert not uses.startswith("./.github/actions/setup-"), step.get("name")
    assembled = next(
        i for i, r in enumerate(runs) if "provisa-trino-plugins-${VERSION}.tar.gz" in r
    )
    assert assembled < install
    # The core image assets and their manifest go in beside them, named as the release names
    # them and install-host.sh reads them on x86_64 (core_images_manifest_name).
    assert "cp artifacts/core-images-amd64-tarball/* assets/" in runs[assembled]
    action = (REPO / ".github" / "actions" / "release-metadata" / "action.yml").read_text()
    assert 'core_images_amd64_manifest_name=provisa-core-images-amd64-${TAG}.sha256"' in action
    # Dispatchable on its own, on the assets of a named dry run.
    dispatch = workflow[True]["workflow_dispatch"]["inputs"]
    assert set(dispatch) == {"version", "run_id", "overlay_python"}
    assert dispatch["version"]["required"] and dispatch["run_id"]["required"]
    # Called with the run whose assets it installs when they are not the calling run's own
    # (build-dmg.yml legs, REQ-1989 amended 2026-12-17): empty, this run's.
    called = workflow[True]["workflow_call"]["inputs"]
    assert set(called) == {"version", "run_id"}
    assert called["run_id"]["default"] == "" and not called["run_id"]["required"]


def test_a_dispatch_can_prove_a_python_fix_on_a_prior_runs_assets():
    """A release fix is proven by installing an earlier dry run's assets with only the dispatched
    ref's changed provisa/*.py files over its provisa wheel (maintainer 2026-12-06: do not rebuild
    every asset). Off by default and never on the called leg; anything else changed under
    provisa/ is refused, and the wheel's RECORD is rewritten by `wheel pack`."""
    workflow = yaml.safe_load(_INSTALL_LEG.read_text())
    spec = workflow[True]["workflow_dispatch"]["inputs"]["overlay_python"]
    assert spec["type"] == "boolean" and spec["default"] is False
    # The overlay is made where the local pip index is built (REQ-1989, amended 2026-12-08): after
    # the run's wheels are checked and laid out, before the staged wheels' SHA-256 is recorded, so
    # the overlaid wheel is the one the index serves and the install takes.
    steps = _install_jobs()["local-pip-index"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    (overlay,) = [i for i, s in enumerate(steps) if "overlay" in str(s.get("name", "")).lower()]
    assert steps[overlay]["if"] == "inputs.run_id != '' && inputs.overlay_python"
    laid_out = next(i for i, r in enumerate(runs) if "mkdir first-party" in r)
    recorded = next(i for i, r in enumerate(runs) if "record --root first-party" in r)
    assert laid_out < overlay < recorded
    assert not any("overlay" in str(s.get("name", "")).lower() for s in _install_job()["steps"])
    body = runs[overlay]
    assert "--diff-filter=DR" in body and "grep -v '\\.py$'" in body
    assert "wheel unpack" in body and "wheel pack" in body


def test_the_install_leg_authenticates_install_host_through_sudo():
    """install-host.sh's GitHub API requests carry the job token: unauthenticated they share the
    runner IP's 60 an hour and answered 403 (run 47142281433). sudo resets the environment, so the
    step names GITHUB_TOKEN in --preserve-env."""
    steps = _install_job()["steps"]
    (install,) = [s for s in steps if "scripts/install-host.sh" in str(s.get("run", ""))]
    assert install["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert str(install["run"]).startswith(
        "sudo --preserve-env=GITHUB_TOKEN,PIP_INDEX_URL,UV_DEFAULT_INDEX,PROVISA_PGWIRE_BUNDLE_SEED scripts/install-host.sh "
    )
    # The script sends the token to the API host only.
    script = (REPO / "scripts" / "install-host.sh").read_text()
    assert 'curl -H "Authorization: Bearer ${GITHUB_TOKEN}" "$@"' in script
    assert "--location-trusted" not in script


def test_the_install_takes_the_bundles_from_the_runs_cache_and_one_job_asks_maven_for_them():
    """REQ-1989: packaging runs 48560232545 and 48944610636 fetched the pgwire bundles from Maven
    Central on the install host and were refused with HTTP 429. The install is given the restored
    bundles as its seed; a separate job, which the install does not wait on, proves the published
    coordinates still answer."""
    from provisa.runtime_deps.stage_pgwire_bundles import SEED_ENV

    jobs = _install_jobs()
    steps = jobs["install-host"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    [restored] = _pgwire_step(steps, "restore")
    (seeded,) = [i for i, r in enumerate(runs) if "$PROVISA_PGWIRE_BUNDLES" in r]
    (install,) = [i for i, r in enumerate(runs) if "scripts/install-host.sh" in r]
    assert restored < seeded < install
    assert f'mv "$PROVISA_PGWIRE_BUNDLES" {steps[install]["env"][SEED_ENV]}' in runs[seeded]
    asked = [
        name
        for name, job in jobs.items()
        if any("check_published_bundles.py" in str(s.get("run", "")) for s in job["steps"])
    ]
    assert asked == ["published-bundles"]
    assert "published-bundles" not in jobs["install-host"]["needs"]


def test_the_install_leg_runs_the_smoke_checks_against_the_installed_host():
    steps = _install_job()["steps"]
    runs = [" ".join(str(s.get("run", "")).split()) for s in steps]
    install = next(i for i, r in enumerate(runs) if "scripts/install-host.sh" in r)
    smoke = next(i for i, r in enumerate(runs) if "tests/smoke/test_main_is_startable.py" in r)
    assert install < smoke
    assert runs[smoke].startswith(".venv/bin/python -m pytest -m isolated ")
    env = steps[smoke]["env"]
    assert env["PROVISA_SMOKE_INSTALLED"] == "1"
    # What the smoke run is told is what install-host.sh installed by default.
    defaults = (REPO / "scripts" / "install-host.sh").read_text()
    for key, default in (
        ("PROVISA_SMOKE_INSTALL_PREFIX", "INSTALL_HOST_DEFAULT_PREFIX"),
        ("PROVISA_SMOKE_INSTALL_CONFIG_DIR", "INSTALL_HOST_DEFAULT_CONFIG_DIR"),
        ("PROVISA_SMOKE_INSTALL_DATA_DIR", "INSTALL_HOST_DEFAULT_DATA_DIR"),
    ):
        assert f'{default}="{env[key]}"' in defaults, key
    assert f"INSTALL_HOST_DEFAULT_API_PORT={env['PROVISA_SMOKE_INSTALL_API_PORT']}" in defaults
    assert f"INSTALL_HOST_DEFAULT_UI_PORT={env['PROVISA_SMOKE_INSTALL_UI_PORT']}" in defaults
    # The smoke module reads every one of them in its installed-host mode.
    module = (REPO / "tests" / "smoke" / "test_main_is_startable.py").read_text()
    assert 'os.environ.get("PROVISA_SMOKE_INSTALLED") == "1"' in module
    for name in ("PREFIX", "CONFIG_DIR", "DATA_DIR", "API_PORT", "UI_PORT"):
        assert f'"{name}"' in module, name
    assert "continue-on-error" not in steps[smoke]
    upload = next(s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact"))
    assert upload["if"] == "always()"


def test_the_dry_run_is_numbered_as_the_next_release(tmp_path):
    def git(*args: str, cwd: Path = tmp_path) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    git("clone", "-q", str(origin), str(work))
    git("-c", "user.email=t@example.test", "-c", "user.name=t", "commit", "-q", "--allow-empty",
        "-m", "one", cwd=work)  # fmt: skip
    git("tag", "v0.1.0-alpha.5", cwd=work)
    git("push", "-q", "origin", "main", "--tags", cwd=work)
    nightly = _script("release_nightly")
    assert nightly.upcoming(work) == "v0.1.0-alpha.6"
    # An open alpha (its branch, untagged) is the release before the next one.
    git("push", "-q", "origin", "main:refs/heads/release/v0.1.0-alpha.6", cwd=work)
    assert nightly.upcoming(work) == "v0.1.0-alpha.7"


def test_release_ready_reads_every_lane_on_one_commit_of_the_pin(monkeypatch, capsys):
    gate = _script("release_gate")
    asked = []

    def state(workflow, branch, sha):
        asked.append((workflow, branch, sha))
        return "completed success https://example.test/run"

    monkeypatch.setattr(gate, "run_state", state)
    assert gate.main(["--ready", "--sha", "c0ffee"]) == 0
    lanes = [*gate.NIGHTLY_LANES.values(), *gate.NIGHTLY_REPORTED.values()]
    every = [w for workflows in lanes for w in workflows]
    assert asked == [(w, "nightly/main", "c0ffee") for w in every]
    out = capsys.readouterr().out
    assert "Release-ready: c0ffee" in out
    for lane in _NIGHTLY_LANE_NAMES:
        assert f"| {lane} |" in out, lane


@pytest.mark.parametrize(
    "workflow",
    [
        "unit-tests.yml",
        "lint.yml",
        "requirements-ci.yml",
        "integration-suite.yml",
        "ui-e2e-core.yml",
        "build-dmg.yml",
        "build-duckdb-extensions.yml",
    ],
)
@pytest.mark.parametrize(
    "bad", ["completed failure u", "completed cancelled u", "in_progress  u", "never run  "]
)
def test_release_ready_is_red_when_any_lane_is_not_green(workflow, bad, monkeypatch, capsys):
    gate = _script("release_gate")
    monkeypatch.setattr(
        gate,
        "run_state",
        lambda w, branch, sha: bad if w == workflow else "completed success u",
    )
    assert gate.main(["--ready", "--sha", "c0ffee"]) == 1
    out = capsys.readouterr().out
    assert "Not release-ready: c0ffee" in out and f"`{workflow}` | {bad}" in out


def test_release_ready_stops_when_a_lookup_cannot_answer(monkeypatch, capsys):
    gate = _script("release_gate")

    def broken(workflow, branch, sha):
        raise gate.LookupFailed("gh run list: HTTP 502")

    monkeypatch.setattr(gate, "run_state", broken)
    assert gate.main(["--ready", "--sha", "c0ffee"]) == 1
    assert "HTTP 502" in capsys.readouterr().out


def test_release_ready_runs_daily_reads_the_pin_and_can_change_nothing():
    workflow = yaml.safe_load(_RELEASE_READY.read_text())
    assert [entry["cron"] for entry in workflow[True]["schedule"]] == ["30 20 * * *"]
    assert "workflow_dispatch" in workflow[True]
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["ready"]
    assert job["outputs"]["sha"] == "${{ steps.night.outputs.sha }}"
    runs = [str(s.get("run", "")) for s in job["steps"]]
    assert any("git ls-remote origin refs/heads/nightly/main" in r for r in runs)
    check = next(s for s in job["steps"] if "release_gate.py --ready" in str(s.get("run", "")))
    assert check["env"]["SHA"] == "${{ steps.night.outputs.sha }}"
    assert '--sha "$SHA"' in check["run"] and "set -euo pipefail" in check["run"]


@pytest.mark.parametrize("path", [_NIGHTLY_MAIN, _RELEASE_READY])
def test_the_nightly_and_the_summary_publish_nothing(path):
    code = _code(path)
    assert not _LEAVES_THE_RUN.search(code), path.name
    assert "publish=true" not in code and "gh release" not in code and "git tag" not in code


def test_the_reasoner_bundle_is_built_checked_signed_and_kept_never_published():
    # REQ-2138: the reasoner jar's Central bundle is built from source by the pinned javac, its
    # sum checked against reasoner_bundle's pin by the build script, signed and kept as a workflow
    # artifact; the Maven Central promote is a separate step the maintainer confirms.
    path = REPO / ".github" / "workflows" / "reasoner-maven-bundle.yml"
    workflow = yaml.safe_load(path.read_text())
    assert set(workflow[True]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["bundle"]["steps"]
    runs = [str(s.get("run") or "") for s in steps]
    build = [i for i, r in enumerate(runs) if "scripts/ci/reasoner_maven_bundle.py bundles" in r]
    sign = [i for i, r in enumerate(runs) if "--detach-sign" in r and "central-bundle.zip" in r]
    keep = [
        i
        for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert len(build) == len(sign) == len(keep) == 1 and build[0] < sign[0] < keep[0]
    assert (REPO / "scripts" / "ci" / "reasoner_maven_bundle.py").is_file()
    text = path.read_text()
    for publish in ("central.sonatype", "oss.sonatype", "curl", "mvn deploy", "gh release"):
        assert publish not in text, publish


def test_the_reasoner_build_refuses_a_jar_whose_sum_is_not_the_pinned_one(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "reasoner_maven_bundle", REPO / "scripts" / "ci" / "reasoner_maven_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def build(out, **_):
        out.write_bytes(b"not the pinned jar")
        return "0" * 64

    monkeypatch.setattr(module, "build_jar", build)
    assert module.main(["reasoner_maven_bundle.py", str(tmp_path)]) == 1
    assert not (tmp_path / "sizes.json").exists()

    pinned = module.REASONER.sha256
    monkeypatch.setattr(module, "build_jar", lambda out, **_: (out.write_bytes(b"j"), pinned)[1])
    assert module.main(["reasoner_maven_bundle.py", str(tmp_path / "ok")]) == 0
    version = tmp_path / "ok" / module.REASONER.artifact / "io" / "simpleishard"
    version = version / module.REASONER.artifact / module.REASONER.version
    stem = f"{module.REASONER.artifact}-{module.REASONER.version}"
    for name in (f"{stem}.jar", f"{stem}.pom", f"{stem}-sources.jar", f"{stem}-javadoc.jar"):
        assert (version / name).is_file() and (version / f"{name}.sha256").is_file(), name


def test_the_reasoner_jar_is_reproducible_from_its_entries(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "reasoner_maven_bundle", REPO / "scripts" / "ci" / "reasoner_maven_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.write_jar({"b.class": b"b", "a/A.class": b"a"}, tmp_path / "one.jar")
    module.write_jar({"a/A.class": b"a", "b.class": b"b"}, tmp_path / "two.jar")
    assert (tmp_path / "one.jar").read_bytes() == (tmp_path / "two.jar").read_bytes()


# REQ-1989: no workflow keeps Docker images in the GitHub Actions cache. One lane's image cache
# (images-<lane>-*) is about 5.6 GB, each suite lane saves its own, and the repository's quota is
# 10 GB: main's nightly and release/* runs saving them evicted main's pinned maven-jars,
# pgwire-bundles and trino-plugins entries within hours, and the lanes after that fetched from
# Maven Central and were refused with HTTP 429 (release 520 runs 50973707830 and 50990508638).
# The hourly keeper (pgwire-bundle-cache.yml) cannot hold them: GitHub fired its schedule 4 to 10
# hours apart (2026-12-18..22). Images are pulled through the registry mirror instead.


def _image_cache_steps():
    for path in WORKFLOWS + ACTIONS:
        doc = yaml.safe_load(path.read_text())
        jobs = doc.get("jobs") or {}
        step_lists = [job.get("steps") or [] for job in jobs.values()]
        if "runs" in doc:
            step_lists.append(doc["runs"].get("steps") or [])
        for steps in step_lists:
            for step in steps:
                key = str((step.get("with") or {}).get("key", ""))
                if key.startswith("images-"):
                    yield path, step


def test_no_workflow_keeps_docker_images_in_the_actions_cache():
    assert not [(p.name, s.get("name")) for p, s in _image_cache_steps()]
    for path in WORKFLOWS + ACTIONS:
        text = path.read_text()
        assert "images.tar.zst" not in text, f"{path.name} archives images for the cache"
        doc = yaml.safe_load(text)
        on = doc.get(True, doc.get("on")) or {}
        inputs = (on.get("workflow_call") or {}).get("inputs") or {} if isinstance(on, dict) else {}
        assert "image-cache" not in inputs, f"{path.name} still offers image-cache"
        for name, job in (doc.get("jobs") or {}).items():
            assert "image-cache" not in (job.get("with") or {}), f"{path.name}: {name}"


def test_a_cache_prune_workflow_runs_on_branch_delete_and_a_schedule_with_actions_write():
    path = REPO / ".github/workflows/cache-prune.yml"
    doc = yaml.safe_load(path.read_text())
    on = doc[True] if True in doc else doc["on"]
    assert "delete" in on
    assert on["schedule"] and on["schedule"][0]["cron"]
    assert doc["permissions"]["actions"] == "write"
    jobs = doc["jobs"]
    deleted = jobs["deleted-branch"]
    assert "github.event_name == 'delete'" in deleted["if"]
    assert "github.event.ref_type == 'branch'" in deleted["if"]
    run = "\n".join(s.get("run", "") for s in deleted["steps"])
    assert "actions/caches?ref=refs/heads/$BRANCH" in run
    assert "-X DELETE" in run
    sweep = jobs["sweep"]
    assert "github.event_name == 'schedule'" in sweep["if"]
    # One run waits in the concurrency group at a time, so a deletion's run cancels a waiting
    # sweep: it does the sweep's work itself, after its own branch's.
    assert "github.event_name == 'delete'" in sweep["if"]
    assert "!cancelled()" in sweep["if"]
    assert sweep["needs"] == "deleted-branch"
    run = "\n".join(s.get("run", "") for s in sweep["steps"])
    assert "repos/$REPO/branches" in run
    assert "images-*" in run
    assert "refs/heads/main|refs/heads/release/*" not in run
    assert "-X DELETE" in run


def _prune_script(job: str) -> str:
    doc = yaml.safe_load((REPO / ".github/workflows/cache-prune.yml").read_text())
    return "\n".join(s["run"] for s in doc["jobs"][job]["steps"] if "run" in s)


def _cache(
    id_: int,
    ref: str,
    key: str,
    size: int = 1,
    used: str = "2026-12-25T00:00:00Z",
    created: str = "2026-12-20T00:00:00Z",
):
    return {
        "id": id_,
        "ref": ref,
        "key": key,
        "size_in_bytes": size,
        "last_accessed_at": used,
        "created_at": created,
    }


_SMALL_STORE = [
    _cache(1, "refs/heads/main", "images-core-1of6-x"),
    _cache(2, "refs/heads/release/v1", "images-app-x"),
    _cache(3, "refs/heads/feat/live", "images-core-1of6-x"),
    _cache(4, "refs/heads/feat/live", "trino-plugins-abc"),
    _cache(5, "refs/heads/gone", "trino-plugins-abc"),
    _cache(6, "refs/heads/main", "trino-plugins-abc"),
    _cache(7, "refs/heads/gone", "images-core-1of6-x"),
    _cache(9, "refs/pull/12/merge", "images-app-x"),
]


def _run_prune(
    tmp_path,
    job: str,
    caches: list[dict],
    *,
    branches: tuple[str, ...] = ("main", "release/v1", "feat/live"),
    runs: tuple[dict, ...] = (),
    env: dict[str, str] | None = None,
) -> tuple[list[int], str]:
    """Run a cache-prune job's script against a `gh` that answers from recorded API objects
    through the script's own --jq filter. Returns the ids deleted, in order, and the output."""
    log = tmp_path / "deletes"
    store = tmp_path / "store.json"
    store.write_text(
        json.dumps({"caches": caches, "branches": [{"name": b} for b in branches], "runs": runs})
    )
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'if [ "$2" = "-X" ]; then echo "$4" >> "$GH_LOG"; exit 0; fi\n'
        '[ "$1 $2 $4" = "api --paginate --jq" ] || { echo "unexpected: $*" >&2; exit 1; }\n'
        'case "$3" in\n'
        "  repos/o/r/branches[?]*) pick=.branches ;;\n"
        "  repos/o/r/actions/caches[?]*)\n"
        '    ref=""\n'
        '    case "$3" in *[?]ref=*) ref="${3#*[?]ref=}"; ref="${ref%%&*}" ;; esac\n'
        "    pick='{actions_caches: [.caches[] | select($v == \"\" or .ref == $v)]}'\n"
        '    set -- "$1" "$2" "$ref" "$4" "$5" ;;\n'
        "  repos/o/r/actions/runs[?]status=*)\n"
        '    status="${3#*status=}"; status="${status%%&*}"\n'
        "    pick='{workflow_runs: [.runs[] | select(.status == $v)]}'\n"
        '    set -- "$1" "$2" "$status" "$4" "$5" ;;\n'
        '  *) echo "unexpected: $*" >&2; exit 1 ;;\n'
        "esac\n"
        'jq --arg v "$3" "$pick" "$GH_STORE" | jq -r "$5"\n'
    )
    fake.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", _prune_script(job)],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{fake.parent}:{os.environ['PATH']}",
            "GH_LOG": str(log),
            "GH_STORE": str(store),
            "REPO": "o/r",
            **(env or {}),
        },
    )
    assert done.returncode == 0, done.stdout + done.stderr
    deleted = log.read_text().split() if log.exists() else []
    prefix = "repos/o/r/actions/caches/"
    assert all(d.startswith(prefix) for d in deleted), deleted
    return [int(d.removeprefix(prefix)) for d in deleted], done.stdout


def test_the_sweep_deletes_gone_branches_caches_and_every_image_cache(tmp_path):
    """An images-* entry saved by a release branch cut before lane.yml stopped saving them is
    swept on main's schedule too, so a release branch's old lane.yml cannot keep filling the quota."""
    deleted, _ = _run_prune(tmp_path, "sweep", _SMALL_STORE)
    assert sorted(deleted) == [1, 2, 3, 5, 7, 9]


def test_a_deleted_branch_loses_every_cache_it_saved(tmp_path):
    deleted, _ = _run_prune(tmp_path, "deleted-branch", _SMALL_STORE, env={"BRANCH": "gone"})
    assert deleted == [5, 7]


_REL_REF = "refs/heads/release/v0.1.0-alpha.522"
_RELEASE_TAG = "refs/tags/v0.1.0-alpha.520"
_FIX = "refs/heads/fix/otel-batch-drop"

# The repository's store on 2026-12-25 (10.6 GB in 95 entries), its largest entries. No tag held
# any that day: 101 and 102 are alpha.520's extension builds as of 2026-12-23, sizes rounded.
_RECORDED_STORE = [
    _cache(12724805310, _REL_REF, "buildkit-blob-1-a", 1945884039, "2026-12-25T03:28:11.930576Z"),
    _cache(12557268519, "refs/heads/main", "pgwire-X64", 1364469292, "2026-12-25T08:28:09.379860Z"),
    _cache(12690064619, "refs/heads/main", "pgwire-ARM", 1287013820, "2026-12-25T07:01:39.234953Z"),
    _cache(12559632916, "refs/heads/main", "trino-jars", 818277578, "2026-12-25T08:28:01.037067Z"),
    _cache(12724644814, _REL_REF, "buildkit-blob-1-b", 781314654, "2026-12-25T03:21:18.708299Z"),
    _cache(12724609730, _REL_REF, "buildkit-blob-1-c", 441591509, "2026-12-25T03:19:35.393330Z"),
    _cache(12723260706, _REL_REF, "pgjdbc-gradle-f", 325407162, "2026-12-25T02:34:17.000507Z"),
    _cache(12728178125, _FIX, "cargo-registry-4", 26093891, "2026-12-25T05:15:29.749343Z"),
    _cache(101, _RELEASE_TAG, "pgext-v2-Linux-X64", 4000000000, "2026-12-23T04:00:00.000000Z"),
    _cache(102, _RELEASE_TAG, "vcpkg-Linux-X64", 3000000000, "2026-12-23T04:00:00.000000Z"),
]
_RECORDED_BRANCHES = ("main", "release/v0.1.0-alpha.522", "fix/otel-batch-drop")
_FILLER = 2_000_000_000


def _ci_run(branch: str, status: str, event: str = "workflow_dispatch") -> dict:
    return {"head_branch": branch, "status": status, "event": event}


def test_a_finished_tags_caches_go_and_a_live_release_keeps_its_own(tmp_path):
    """With the tag's 7 GB gone the store is under the limit, so the release keeps every build."""
    runs = (_ci_run("v0.1.0-alpha.520", "completed"),)
    deleted, _ = _run_prune(
        tmp_path, "sweep", _RECORDED_STORE, branches=_RECORDED_BRANCHES, runs=runs
    )
    assert sorted(deleted) == [101, 102]


@pytest.mark.parametrize("status", ["requested", "waiting", "pending", "queued", "in_progress"])
def test_a_tag_a_run_is_using_keeps_its_caches(tmp_path, status):
    runs = (_ci_run("v0.1.0-alpha.520", status),)
    deleted, _ = _run_prune(
        tmp_path, "sweep", _RECORDED_STORE, branches=_RECORDED_BRANCHES, runs=runs
    )
    assert not {101, 102} & set(deleted)


def test_a_finished_releases_deleted_branch_loses_its_caches(tmp_path):
    deleted, _ = _run_prune(
        tmp_path, "sweep", _RECORDED_STORE, branches=("main", "fix/otel-batch-drop")
    )
    assert sorted(deleted) == [101, 102, 12723260706, 12724609730, 12724644814, 12724805310]


def test_a_store_over_the_limit_loses_its_least_recently_used_entries_until_it_fits(tmp_path):
    """8.99 GB with the filler: the oldest three outside main go (325, 442 and 781 MB), which leaves
    7.44 GB, and the newer ones stay."""
    store = [c for c in _RECORDED_STORE if c["ref"] != _RELEASE_TAG] + [
        _cache(103, "refs/heads/main", "filler", _FILLER, "2026-12-20T00:00:00.000000Z")
    ]
    deleted, _ = _run_prune(tmp_path, "sweep", store, branches=_RECORDED_BRANCHES)
    assert deleted == [12723260706, 12724609730, 12724644814]


def test_a_store_over_the_limit_never_loses_an_entry_of_main_or_of_a_ref_in_use(tmp_path):
    """The two oldest entries are main's and the running release's; only the idle branch's goes,
    and a store still over the limit says so without failing."""
    store = [c for c in _RECORDED_STORE if c["ref"] != _RELEASE_TAG] + [
        _cache(103, "refs/heads/main", "filler", _FILLER, "2026-12-20T00:00:00.000000Z")
    ]
    runs = (_ci_run("release/v0.1.0-alpha.522", "queued", "push"),)
    deleted, out = _run_prune(tmp_path, "sweep", store, branches=_RECORDED_BRANCHES, runs=runs)
    assert deleted == [12728178125]
    assert "still over" in out


@pytest.mark.parametrize(("status", "expected"), [("in_progress", []), ("completed", [104])])
def test_a_pull_requests_entry_stays_while_any_pull_request_run_is_active(
    tmp_path, status, expected
):
    """A run names its pull request's source branch, not refs/pull/N/merge, so any active
    pull request run holds every pull request's entries."""
    store = [
        _cache(103, "refs/heads/main", "filler", 7_000_000_000),
        _cache(104, "refs/pull/12/merge", "pgext-v2", _FILLER),
    ]
    runs = (_ci_run("fix/from-a-fork", status, "pull_request"),)
    deleted, _ = _run_prune(tmp_path, "sweep", store, runs=runs)
    assert deleted == expected


def test_the_sweep_keeps_only_the_newest_of_mains_rust_builds(tmp_path):
    """rust-build-cache.yml writes one of about 230 MB most nights. The newest is the one saved last,
    not the one read last: a branch behind main still reads an older one. A store under the limit
    loses the older ones too, whatever toolchain they name, and no other entry."""
    main, old, new = (
        "refs/heads/main",
        "rust-build-Linux-a-rustc1.94.0-",
        "rust-build-Linux-a-rustc1.95.0-",
    )
    store = [
        _cache(
            1, main, f"{old}t1", 230_000_000, "2027-01-04T09:00:00.5Z", "2027-01-01T05:04:00.1Z"
        ),
        _cache(
            2, main, f"{new}t3", 230_000_000, "2027-01-03T05:04:00.3Z", "2027-01-03T05:04:00.3Z"
        ),
        _cache(
            3, main, f"{new}t2", 230_000_000, "2027-01-04T08:00:00.2Z", "2027-01-02T05:04:00.2Z"
        ),
        _cache(4, main, "trino-plugins-abc", created="2026-12-01T00:00:00Z"),
        _cache(5, "refs/heads/feat/live", f"{new}t4", created="2027-01-04T05:04:00.4Z"),
    ]
    deleted, _ = _run_prune(tmp_path, "sweep", store)
    assert sorted(deleted) == [1, 3]


# REQ-1989 (CI caches): no test image floats. A floating CosmosDB emulator tag broke release 512's
# integration lane on 2026-11-23, so every image docker-compose.test.yml pulls is pinned by digest.
_PINNED_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(?::[0-9]+/[a-z0-9._/-]+)?@sha256:[0-9a-f]{64}$")


def test_every_test_compose_image_is_pinned_by_digest_with_its_tag_beside_it():
    path = REPO / "docker-compose.test.yml"
    services = yaml.safe_load(path.read_text())["services"]
    lines = path.read_text().splitlines()
    pulled = {n: s["image"] for n, s in services.items() if "image" in s and "build" not in s}
    assert pulled, "docker-compose.test.yml pulls no image"
    for name, image in pulled.items():
        assert _PINNED_IMAGE.match(image), f"{name}: {image} is not pinned by digest"
    # Each pin's line (an alias line repeats the anchor's) carries the tag it was resolved from.
    for line in lines:
        if "@sha256:" in line and line.strip().startswith("image:"):
            ref = line.split("@sha256:")[0].split()[-1]
            comment = line.partition("#")[2].strip()
            assert comment.startswith(f"{ref}:"), f"no tag comment beside: {line.strip()}"


def _zaychik_dockerfile() -> str:
    return (REPO / "zaychik" / "Dockerfile").read_text()


def test_zaychik_go_offline_logs_its_fetch_and_retries_through_the_resolver():
    """Run 45456550808: `mvn ...:go-offline -q` failed the image build on one "Could not find
    artifact maven-dependency-plugin:jar:3.11.0 in central" for a jar Central serves; `-q` hid the
    resolver's detail. The fetch logs in full (-B -e, no -q) and transient failures are retried by
    the resolver's own retry settings, not by a shell loop around mvn."""
    text = _zaychik_dockerfile()
    runs = re.findall(r"^RUN (.*?)(?<!\\)$", text, re.M | re.S)
    go_offline = [r for r in runs if "go-offline" in r]
    assert len(go_offline) == 1, go_offline
    cmd = go_offline[0]
    assert cmd.split() == ["mvn", "-B", "-e", "${DEPENDENCY_PLUGIN}:go-offline"], cmd
    assert not any(re.search(r"\b(for|while|until)\b", r) for r in runs), runs
    maven_args = re.search(r'^ENV MAVEN_ARGS="([^"]*)"$', text, re.M)
    assert maven_args, "the resolver's transport retry settings are gone"
    props = dict(p.removeprefix("-D").split("=", 1) for p in maven_args.group(1).split())
    assert int(props["aether.connector.http.retryHandler.count"]) >= 5, props
    assert int(props["aether.connector.http.retryHandler.interval"]) >= 10000, props
    assert int(props["aether.connector.http.retryHandler.intervalMax"]) >= 60000, props
    assert int(props["maven.wagon.http.retryHandler.count"]) >= 5, props
    assert {"429", "502", "503", "504"} <= set(
        props["aether.connector.http.retryHandler.serviceUnavailable"].split(",")
    ), props
    # No mirror or alternate repository: artifacts come only from Maven Central.
    assert "mirror" not in text.lower() and "settings.xml" not in text, text


def test_the_nixos_guest_stages_what_the_ubuntu_lanes_stage_before_its_tests():
    """REQ-294: a running Provisa never installs a DuckDB extension or fetches a connector bundle.
    The Ubuntu lanes stage both before they run (.github/actions/setup-python, suite-prepare.sh);
    the NixOS guest staged neither, and every core shard's sources were refused with
    ExtensionNotStaged or BundleNotStaged, the deploy job's service and unit tests too (run
    45680556710). The guest runs the same staging, the bundles by the very line the Ubuntu lanes
    run."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    stage_extensions = "uv run --no-sync python scripts/stage_duckdb_extensions.py"
    prepare = (REPO / "scripts" / "ci" / "lanes" / "suite-prepare.sh").read_text()
    (bundles,) = [
        line
        for line in prepare.splitlines()
        if "provisa.runtime_deps.stage_pgwire_bundles" in line and "--only file" in line
    ]

    def guest_run(job: str, name: str) -> tuple[int, str]:
        steps = jobs[job]["steps"]
        names = [s.get("name") for s in steps]
        run = steps[names.index(name)]["run"]
        assert run.lstrip().startswith(_IN_THE_GUEST), (job, name)
        return names.index(name), run

    _, deps = guest_run("host", "Install dependencies")
    assert stage_extensions in deps
    at, stage = guest_run("lane", "Stage DuckDB extensions and connector bundles")
    assert stage_extensions in stage
    assert bundles.strip() in stage
    names = [s.get("name") for s in jobs["lane"]["steps"]]
    assert names.index("Install dependencies") < at < names.index("Run lane")


def test_the_nixos_ci_host_has_what_the_ubuntu_lanes_install_for_the_suites():
    """The Ubuntu lanes apt-get gocryptfs and fuse3 (test_org_folder_crypt.py, REQ-1992); the
    NixOS CI host had no gocryptfs (run 45680556710). The suites also start tools by FHS paths
    (/bin/bash, PATH=/usr/bin:/bin): the CI host serves those through envfs."""
    nix = (REPO / "packaging" / "nixos" / "configuration.nix").read_text()
    packages = nix.split("environment.systemPackages", 1)[1].split("];", 1)[0]
    assert re.search(r"^\s*gocryptfs$", packages, flags=re.M)
    assert re.search(r"^\s*fuse3$", packages, flags=re.M)
    assert "services.envfs" in nix and "enable = true;" in nix.split("services.envfs", 1)[1]
    # A user's host is given preinstall.nix, never the CI host's FHS emulation.
    assert "envfs" not in (REPO / "packaging" / "nixos" / "preinstall.nix").read_text()


def test_the_unit_suite_runs_in_twenty_eight_shards():
    """At twelve shards the slowest took 20:29 of tests, over the 20-minute budget (unit_shard.py
    BUDGET_SECONDS), in run 51506489200, and 19:53 in run 51501351673; at sixteen it took 15:24,
    over the 15-minute target, in run 51517750032; at eighteen it took 20:47 in run
    51672629491; at twenty the average shard took 14:01 and the slowest 22:59, and the job's
    30-minute limit cancelled it after all its tests had passed, in run 53038205385. The other workflows that split tests/unit take the same list (their own tests
    compare it with this one)."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "unit-tests.yml").read_text())["jobs"]
    assert jobs["shard"]["strategy"]["matrix"]["shard"] == list(range(1, 29))


def test_the_unit_shards_keep_the_logs_of_the_servers_their_tests_launch():
    """A unit test that launches a server (tests/integration/worker_boot_harness.py,
    isolated_server.py) copies its log to PROVISA_TEST_SERVER_LOG_DIR when the run names one, as
    lane.yml does. Without it a server-side reason ("a GraphQL read is not kept: ...") never
    reached the unit lane's artifacts, and a timing failure was inferred rather than read. A
    failed shard uploads the directory under its own name."""
    steps = _workflow_jobs("unit-tests.yml")["shard"]["steps"]
    tests = _step_running(steps, "pytest -p unit_shard tests/unit")
    log_dir = tests["env"]["PROVISA_TEST_SERVER_LOG_DIR"]
    assert log_dir == "${{ github.workspace }}/results/unit/server-logs"
    (upload,) = [
        s
        for s in steps
        if str(s.get("uses", "")).startswith("actions/upload-artifact")
        and str((s.get("with") or {}).get("name", "")).startswith("server-logs-")
    ]
    assert upload["if"] == "failure()"
    assert upload["with"]["name"] == "server-logs-unit-${{ matrix.shard }}"
    assert upload["with"]["path"] == log_dir
    assert upload["with"]["if-no-files-found"] == "ignore"


def test_the_nixos_unit_tests_run_in_shards_that_fit_the_guest():
    """In one guest tests/unit took over an hour, the deploy job's limit cut it off, and four xdist
    workers of 3 to 4.5 GB each outgrew the guest's 12 GB, so the kernel killed them (runs
    45680556710 and 45720472876). They run in unit-tests.yml's shards, two workers each, split by
    the times unit-tests.yml's plan reads."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    ubuntu = yaml.safe_load((REPO / ".github" / "workflows" / "unit-tests.yml").read_text())["jobs"]
    assert all("tests/unit" not in (s.get("run") or "") for s in jobs["host"]["steps"])
    assert (
        jobs["unit"]["strategy"]["matrix"]["shard"]
        == ubuntu["shard"]["strategy"]["matrix"]["shard"]
    )
    assert "unit-plan" in _needed(jobs, "unit")
    steps = jobs["unit"]["steps"]
    names = [s.get("name") for s in steps]
    run = steps[names.index("Python unit tests")]["run"]
    assert run.lstrip().startswith(_IN_THE_GUEST)
    assert "-p unit_shard tests/unit" in run and " -n 2 " in run
    assert "PROVISA_UNIT_SHARD=${{ matrix.shard }}/${{ strategy.job-total }}" in run
    plan_runs = "\n".join(s.get("run") or "" for s in jobs["unit-plan"]["steps"])
    ubuntu_runs = "\n".join(s.get("run") or "" for s in ubuntu["plan"]["steps"])
    assert "scripts/ci/unit_seconds.sh unit-seconds.json" in plan_runs
    assert "scripts/ci/unit_seconds.sh unit-seconds.json" in ubuntu_runs
    download = next(s for s in steps if s.get("uses") == "actions/download-artifact@v4")
    boot = next(i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/nixos-vm")
    assert steps.index(download) < boot


def test_the_nixos_lanes_have_what_an_app_image_build_takes():
    """test_master_key_survives_recreate_compose.py builds the app image, which takes Pyodide's
    files from PROVISA_NOTEBOOK_DOWNLOADS and this commit's duckdb-ext wheels from
    PROVISA_DUCKDB_EXT_WHEELS; the guest had neither (run 45720472876: KeyError:
    'PROVISA_NOTEBOOK_DOWNLOADS'). The lane fetches both on the runner, copies them into the guest
    and names them for the run."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    steps = jobs["lane"]["steps"]
    uses = [s.get("uses") for s in steps]
    names = [s.get("name") for s in steps]
    boot = uses.index("./.github/actions/nixos-vm")
    assert uses.index("./.github/actions/pyodide-downloads") < boot
    wheels = uses.index("./.github/actions/duckdb-ext-wheels")
    assert wheels < boot and steps[wheels]["with"] == {"phase": "restore"}
    assert "duckdb-ext-wheels" in _needed(jobs, "lane")
    prime = jobs["duckdb-ext-wheels"]["steps"]
    assert any(
        s.get("uses") == "./.github/actions/duckdb-ext-wheels" and s["with"] == {"phase": "prime"}
        for s in prime
    )
    copy = names.index("Pyodide downloads, duckdb-ext wheels and pgwire bundles into the guest")
    assert boot < copy < names.index("Run lane")
    copied = steps[copy]["run"]
    assert '"$PROVISA_NOTEBOOK_DOWNLOADS"' in copied and '"$PROVISA_DUCKDB_EXT_WHEELS"' in copied
    # The restored pgwire bundles go to the guest's runtime-deps cache (default_cache_root), where
    # its stager finds them staged and asks Maven Central nothing.
    assert '"$PROVISA_PGWIRE_BUNDLES"' in copied
    assert "tar -C ~/.cache/provisa/runtime_deps -xf -" in copied
    run = steps[names.index("Run lane")]["run"]
    assert 'export PROVISA_NOTEBOOK_DOWNLOADS="$HOME/.cache/provisa-notebook-downloads"' in run
    assert 'export PROVISA_DUCKDB_EXT_WHEELS="$HOME/duckdb-ext-wheels"' in run


def test_the_nixos_deploy_job_reads_the_services_own_runtime_deps_cache():
    """The CI host's service runs `provisa run --data-dir /var/lib/provisa`, whose bundles are in
    /var/lib/provisa/runtime-deps (provisa/cli.py); the job fetched the AskAmerica bundle into the
    login's ~/.cache/provisa/runtime_deps and looked for its server's log there (run 45720472876:
    No such file or directory)."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "nixos.yml").read_text())["jobs"]
    runs = {s.get("name"): s.get("run") or "" for s in jobs["host"]["steps"]}
    assert (
        "--data-dir /var/lib/provisa"
        in (REPO / "packaging" / "nixos" / "configuration.nix").read_text()
    )
    assert (
        "export PROVISA_RUNTIME_DEPS_CACHE=/var/lib/provisa/runtime-deps"
        in runs["pgwire bundles into the service's cache before the spec"]
    )
    spec = runs[
        "AskAmerica through the deployed UI (add a source; its server listens, its JVM is up)"
    ]
    assert "/var/lib/provisa/runtime-deps/*/pgwire-govdata/pgwire-server.log" in spec
    assert "find /var/lib/provisa -name pgwire-server.log" in runs["Adapter server logs"]
    assert "~/.cache/provisa" not in "\n".join(runs.values())


# The runner image ships packages.microsoft.com as an apt source. A bare `apt-get update` fetches
# it, and a 403 there (run 45900004821) fails any step, though none installs from it. Every
# update goes through scripts/ci/apt-update.sh, which drops the image's Microsoft lists first; the
# one step that installs a Microsoft package (the mssql-odbc action) refreshes only its own list.
_APT_UPDATE_HELPER = REPO / "scripts" / "ci" / "apt-update.sh"
_APT_UPDATE = re.compile(r"\bapt(?:-get)?\b[^\n]*\bupdate\b")


def _run_blocks(node: object) -> list[str]:
    """Every `run:` command in a workflow or action, at any depth (descriptions and inputs are prose)."""
    if isinstance(node, dict):
        found = [node["run"]] if isinstance(node.get("run"), str) else []
        return found + [r for v in node.values() for r in _run_blocks(v)]
    if isinstance(node, list):
        return [r for v in node for r in _run_blocks(v)]
    return []


def _command_text(path: Path) -> str:
    """The commands of a workflow, action or script: a YAML file's `run:` blocks only, comment lines
    dropped, `\\` continuations joined."""
    text = path.read_text()
    if path.suffix in (".yml", ".yaml"):
        text = "\n".join(_run_blocks(yaml.safe_load(text)))
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    return re.sub(r"\\\n\s*", " ", "\n".join(lines))


def test_no_apt_get_update_runs_with_the_microsoft_source_present():
    sources = [*WORKFLOWS, *ACTIONS, *sorted((REPO / "scripts" / "ci").rglob("*.sh"))]
    offenders = []
    for path in sources:
        if path == _APT_UPDATE_HELPER:
            continue
        for line in _command_text(path).splitlines():
            if not _APT_UPDATE.search(line) or "apt-update.sh" in line:
                continue
            if "Dir::Etc::sourceparts=-" in line and "Dir::Etc::sourcelist=" in line:
                continue  # refreshes only the one list it names
            offenders.append(f"{path.relative_to(REPO)}: {line.strip()}")
    assert not offenders, (
        "apt-get update with the runner image's Microsoft source present:\n" + "\n".join(offenders)
    )


def test_the_apt_update_helper_drops_the_microsoft_source_before_it_updates():
    text = _command_text(_APT_UPDATE_HELPER)
    removal = text.index("microsoft-prod.list")
    assert r"packages\.microsoft\.com" in text  # the helper greps for it as a regex
    assert removal < re.search(r"apt-get[^\n]*\bupdate\b", text).start()
    assert os.access(_APT_UPDATE_HELPER, os.X_OK)


# ---- the zaychik image: loaded by every lane that starts it, built only when absent ----------

_ZAYCHIK_ACTION = "./.github/actions/zaychik-image"


def _action_phase(step: dict) -> str | None:
    if step.get("uses") != _ZAYCHIK_ACTION:
        return None
    return (step.get("with") or {}).get("phase")


def _workflow(name: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / name).read_text())


def test_no_compose_service_builds_on_every_up_and_zaychik_builds_only_when_missing():
    """Run 45466227019: a NixOS core lane rebuilt zaychik (mvn go-offline) and Maven Central
    answered 429. `pull_policy: build` is a rebuild on every `up`; zaychik is `missing`: the image
    a lane loaded is used, the build runs only when it is absent."""
    for path in sorted(REPO.glob("docker-compose*.yml")):
        for svc, body in (yaml.safe_load(path.read_text()).get("services") or {}).items():
            assert body.get("pull_policy") != "build", f"{path.name}:{svc}"
    core = yaml.safe_load((REPO / "docker-compose.core.yml").read_text())["services"]["zaychik"]
    assert core["pull_policy"] == "missing"
    assert core["image"] == "zaychik:latest"


def test_the_trino_stack_script_builds_zaychik_only_when_the_image_is_absent():
    text = (REPO / "scripts/ci/lanes/trino-stack-prepare.sh").read_text()
    lines = [
        ln.strip() for ln in text.splitlines() if "build zaychik" in ln and ln.strip()[0] != "#"
    ]
    assert len(lines) == 1, lines
    assert lines[0].startswith("docker image inspect zaychik:latest"), lines[0]
    assert "||" in lines[0], lines[0]


def test_every_lane_that_starts_the_trino_stack_loads_the_primed_zaychik_image():
    """A caller of lane.yml that mounts the Trino plugins starts the core stack: it passes
    zaychik-image and needs a job that primes the image."""
    seen = 0
    for path in WORKFLOWS:
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        for name, job in jobs.items():
            given = job.get("with") or {}
            if (
                job.get("uses") != "./.github/workflows/lane.yml"
                or given.get("trino-plugins") is not True
            ):
                continue
            seen += 1
            where = f"{path.name}:{name}"
            assert given.get("zaychik-image") is True, where
            needs = job.get("needs") or []
            needs = [needs] if isinstance(needs, str) else needs
            primed = [
                n
                for n in needs
                if any(_action_phase(s) == "prime" for s in (jobs[n].get("steps") or []))
            ]
            assert primed, f"{where} needs no job that primes the zaychik image"
    assert seen >= 4


def test_a_job_that_runs_the_trino_stack_script_has_the_zaychik_image_first():
    """Conformance (functions) run 51707165734: the trino.shard-3-of-3 leg uploaded the image it had
    just pulled as the run's artifact and downloaded it 0.6 s later, which GitHub answered with "No
    artifacts found for ID"; the leg measured nothing. `keep` leaves the image on the runner that
    uses it, with no artifact between."""
    steps = _workflow("conformance-functions.yml")["jobs"]["probe"]["steps"]
    order = [
        _action_phase(s) or "run"
        for s in steps
        if _action_phase(s) or "trino-stack-prepare.sh" in (s.get("run") or "")
    ]
    assert order == ["keep", "run"]


def test_no_job_reads_back_the_run_artifact_it_primed_and_no_matrix_job_primes_one():
    """A prime uploads one artifact for the other jobs of the run. A job that restores what it
    primed waits on GitHub listing its own upload (run 51707165734), and each leg of a matrix that
    primes deletes the artifact another leg uploaded (the same run's three trino shards). Both
    want `keep`. ci-leaf-check.yml proves the round trip itself, so it alone does it in one job."""
    primed = 0
    for path in WORKFLOWS:
        for job, body in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            phases: dict[str, set[str]] = {}
            for step in body.get("steps") or []:
                if step.get("uses") in _PRIMED_ARTIFACT:
                    phases.setdefault(step["uses"], set()).add((step.get("with") or {})["phase"])
            for action, ran in phases.items():
                if "prime" not in ran:
                    continue
                primed += 1
                where = f"{path.name}:{job} {action}"
                assert "matrix" not in (body.get("strategy") or {}), f"{where}: a matrix job primes"
                if path.name != "ci-leaf-check.yml":
                    assert "restore" not in ran, f"{where}: restores what it primed"
    assert primed, "no job primes an artifact"


def test_the_nixos_lane_loads_the_primed_zaychik_image_into_the_guest():
    jobs = _workflow("nixos.yml")["jobs"]
    lane = jobs["lane"]
    needs = lane["needs"]
    assert any(
        _action_phase(s) == "prime" for n in needs if n in jobs for s in jobs[n].get("steps") or []
    ), needs
    steps = lane["steps"]
    texts = [(s.get("run") or "") for s in steps]
    restore = next(i for i, s in enumerate(steps) if _action_phase(s) == "restore")
    load = next(i for i, t in enumerate(texts) if "docker load" in t and "vm-run" in t)
    run_lane = next(i for i, t in enumerate(texts) if "run_lane.py" in t)
    assert restore < load < run_lane


def test_arm64_core_images_build_natively_with_a_bound():
    """Under QEMU on an x86 runner the arm64 core-images job took 54 min to 2 h 10 min, and the
    app image's `vite build` stalled 2.5 h in "rendering chunks" (alpha.514, job 140926997608;
    alpha.513's dry run hung 4 h+). It runs on a native arm64 runner with no emulation, and a
    timeout ends a stall as this job's failure instead of an open-ended run."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "release-prebuilt.yml").read_text())[
        "jobs"
    ]
    job = jobs["pull-images-core"]
    assert job["runs-on"] == "ubuntu-24.04-arm"
    assert job["timeout-minutes"] == 60
    uses = [s.get("uses") or "" for s in job["steps"]]
    assert not any(u.startswith("docker/setup-qemu-action") for u in uses), uses


def test_ensure_release_defaults_keep_every_existing_callers_behaviour():
    # No input given: a draft, tagged-name title, the tag's notes page, no target or assets,
    # a prerelease only by the tag's name, an existing release left alone.
    action = yaml.safe_load((REPO / ".github/actions/ensure-release/action.yml").read_text())
    defaults = {name: spec.get("default") for name, spec in action["inputs"].items()}
    assert defaults == {
        "tag": "",
        "title": "",
        "notes": "",
        "target": "",
        "files": "",
        "prerelease": "",
        "draft": "true",
        "fail-if-exists": "false",
    }
    script = action["runs"]["steps"][0]["run"]
    assert "docs/releases/$TAG.md" in script
    assert '--title "${TITLE:-$TAG}"' in script
    assert "*-alpha*|*-beta*|*-rc*) PRERELEASE=true" in script
    assert "--latest=false" in script


_PGWIRE_BUNDLES = "./.github/actions/pgwire-bundles"
# The lane prepare scripts that stage a pgwire bundle (stage_pgwire_bundles) on the runner.
_STAGING_PREPARES = ("scripts/ci/lanes/suite-prepare.sh", "scripts/ci/lanes/ui-core-prepare.sh")
# trino-stack-prepare.sh stages the sharepoint bundle with the sharepoint-cert argument and the
# splunk bundle with pull-splunk; with placeholder-cert alone (the swap lane) it stages none.
_TRINO_STACK_PREPARE = "scripts/ci/lanes/trino-stack-prepare.sh"
_TRINO_STACK_STAGING_ARGS = ("sharepoint-cert", "pull-splunk")


def _prepare_stages_a_bundle(prepare: str) -> bool:
    if any(p in prepare for p in _STAGING_PREPARES):
        return True
    if _TRINO_STACK_PREPARE not in prepare:
        return False
    args = prepare.split(_TRINO_STACK_PREPARE, 1)[1].split()
    return any(a in _TRINO_STACK_STAGING_ARGS for a in args)


def _pgwire_step(steps: list[dict], phase: str) -> list[int]:
    return [
        i
        for i, s in enumerate(steps)
        if s.get("uses") == _PGWIRE_BUNDLES and (s.get("with") or {}).get("phase") == phase
    ]


def _stages_a_bundle(step: dict) -> bool:
    text = f"{step.get('run') or ''}\n{step.get('uses') or ''}"
    # install-host.sh stages every bundle before it starts the service (stage_assets); so does
    # each clean install's `provisa run --demo` in tests/quickstart (pip-quickstart.yml).
    return (
        "stage_pgwire_bundles" in text
        or "scripts/install-host.sh" in text
        or "tests/quickstart/" in text
        or _prepare_stages_a_bundle(text)
    )


def _job_stages_a_bundle(job: dict) -> bool:
    prepare = (job.get("with") or {}).get("prepare") or ""
    if job.get("uses") == LANE and _prepare_stages_a_bundle(prepare):
        return True
    return any(_stages_a_bundle(s) for s in job.get("steps") or [])


# Every workflow with a job that stages a pgwire bundle, found from the workflows themselves: a
# hand-kept list left ui-e2e-trino.yml and nixos.yml out, and each of their runs asked Maven
# Central for the bundles (release 516 run 48560232545: HTTP 429). demo-bundles.yml stages through
# its demo-bundle action and is named.
_BUNDLE_STAGING_WORKFLOWS = sorted(
    {
        path.name
        for path in (REPO / ".github" / "workflows").glob("*.yml")
        if any(
            _job_stages_a_bundle(job)
            for job in (yaml.safe_load(path.read_text()).get("jobs") or {}).values()
        )
    }
    | {"demo-bundles.yml"}
)


def test_the_bundle_staging_workflows_include_every_lane_that_stages_on_the_runner():
    assert {
        "demo-bundles.yml",
        "integration-suite-lanes.yml",
        "nixos.yml",
        "pip-quickstart.yml",
        "release-install-host.yml",
        "ui-e2e-core.yml",
        "ui-e2e-trino.yml",
    } <= set(_BUNDLE_STAGING_WORKFLOWS)
    assert "ui-e2e-swap-amd64.yml" not in _BUNDLE_STAGING_WORKFLOWS


def test_each_clean_install_is_seeded_with_the_restored_bundles():
    """REQ-294, REQ-1989: each clean install's ``provisa run --demo`` stages every pgwire bundle
    (stage_assets). On a shared runner Maven Central refused pgwire-shared-linux-x86_64 with HTTP
    429 before the demo started (run 51115934409). Each quick start job gives the stager the
    bundles its pgwire-bundles step restored as its seed, so the real stager copies them and asks
    Maven nothing; the harness passes the seed through the new user's otherwise clean
    environment."""
    from provisa.runtime_deps.stage_pgwire_bundles import SEED_ENV

    jobs = _workflow_jobs("pip-quickstart.yml")
    quickstarts = [
        (name, job)
        for name, job in jobs.items()
        if any("tests/quickstart/" in (s.get("run") or "") for s in job.get("steps") or [])
    ]
    assert {name for name, _ in quickstarts} == {"pypi", "main-wheel"}
    for name, job in quickstarts:
        steps = job["steps"]
        [restored] = _pgwire_step(steps, "restore")
        [run] = [i for i, s in enumerate(steps) if "tests/quickstart/" in (s.get("run") or "")]
        assert restored < run, name
        assert steps[run]["env"][SEED_ENV] == "${{ env.PROVISA_PGWIRE_BUNDLES }}", name


def test_the_quickstart_harness_passes_the_seed_to_the_clean_install(monkeypatch, tmp_path):
    """The new user's environment keeps the runner's seed (above) and nothing else of the
    session's; without one, as a user's install, it names none."""
    from provisa.runtime_deps.stage_pgwire_bundles import SEED_ENV
    from tests.quickstart import harness

    for kept in (
        "PROVISA_LICENSING_SANDBOX_DIR",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_PROTOCOL",
    ):
        monkeypatch.setenv(kept, "x")
    monkeypatch.setenv(SEED_ENV, str(tmp_path / "seed"))
    assert harness._clean_env(tmp_path, tmp_path)[SEED_ENV] == str(tmp_path / "seed")
    monkeypatch.delenv(SEED_ENV)
    assert SEED_ENV not in harness._clean_env(tmp_path, tmp_path)


@pytest.mark.parametrize("workflow", _BUNDLE_STAGING_WORKFLOWS)
def test_parallel_jobs_restore_the_pgwire_bundles_one_job_staged(workflow):
    """REQ-294: Maven Central is asked for each pgwire bundle once per pin, by one priming job
    (.github/actions/pgwire-bundles, after the project's Python environment), whose cache is keyed
    by the pinned versions. Every job of the workflow that stages a bundle (stage_pgwire_bundles,
    or a prepare script that runs it) needs that job and restores its cache first, so the stager
    finds every bundle staged and fetches none: parallel jobs that each fetched
    pgwire-shared-linux-x86_64 were refused with HTTP 429 (Demo bundles run 46896937727, release
    516 run 48560232545)."""
    jobs = _workflow_jobs(workflow)
    if "pgwire-bundles" not in jobs:
        # A workflow with one staging job primes in that job, before it stages: there is no
        # parallel job to share the bundles with (as polly-bakeoff.yml primes its Trino plugins).
        [(name, job)] = [(n, j) for n, j in jobs.items() if _job_stages_a_bundle(j)]
        steps = job["steps"]
        [primed] = _pgwire_step(steps, "prime")
        [setup] = [
            i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/setup-python"
        ]
        stages = [i for i, s in enumerate(steps) if _stages_a_bundle(s)]
        assert setup < primed < min(stages), name
        return
    prime = jobs["pgwire-bundles"]["steps"]
    [primed] = _pgwire_step(prime, "prime")
    [setup] = [i for i, s in enumerate(prime) if s.get("uses") == "./.github/actions/setup-python"]
    assert setup < primed
    staging = []
    for name, job in jobs.items():
        if name == "pgwire-bundles":
            continue
        prepare = (job.get("with") or {}).get("prepare") or ""
        if job.get("uses") == LANE and _prepare_stages_a_bundle(prepare):
            staging.append(name)
            assert job["with"]["pgwire-bundles"] is True, name
            assert "pgwire-bundles" in job["needs"], name
            continue
        steps = job.get("steps") or []
        stages = [i for i, s in enumerate(steps) if _stages_a_bundle(s)]
        if name == "bundle":  # demo-bundles: the build resolves (and on a miss fetches) bundles
            stages.append(
                next(
                    i
                    for i, s in enumerate(steps)
                    if s.get("uses") == "./.github/actions/demo-bundle"
                )
            )
        if not stages:
            continue
        staging.append(name)
        assert "pgwire-bundles" in job["needs"], name
        [restored] = _pgwire_step(steps, "restore")
        assert restored < min(stages), name
        assert _pgwire_step(steps, "prime") == [], name
    assert staging, f"{workflow}: no job stages a pgwire bundle"


_APP_DOCKERFILES = ("Dockerfile", "Dockerfile.dev")


def _docker_build_commands(run: str) -> list[list[str]]:
    """Each ``docker build`` command of a step's script, as its arguments."""
    import shlex

    joined = run.replace("\\\n", " ")
    commands = []
    for line in joined.splitlines():
        if "docker build" not in line or line.lstrip().startswith("#"):
            continue
        tokens = shlex.split(line[line.index("docker build") :], comments=True)
        commands.append(tokens[2:])
    return commands


def _stages_the_app_assets(args: list[str]) -> bool:
    """A build of Dockerfile or Dockerfile.dev that reaches the stage running stage_assets: the
    repository as its context and no --target (a --target provisa-wheel build stops before it)."""
    if "--target" in args or not args or args[-1] != ".":
        return False
    for flag in ("-f", "--file"):
        if flag in args and args[args.index(flag) + 1] not in _APP_DOCKERFILES:
            return False
    return True


def _app_image_builds(steps: list[dict]) -> list[tuple[int, str]]:
    """(index, the build-context text) of each step building the app image's staging stage."""
    found = []
    for i, step in enumerate(steps):
        uses = step.get("uses") or ""
        if uses.startswith("docker/build-push-action"):
            spec = step.get("with") or {}
            if (
                spec.get("context", ".") == "."
                and spec.get("file", "Dockerfile") in _APP_DOCKERFILES
                and "target" not in spec
            ):
                found.append((i, spec.get("build-contexts") or ""))
            continue
        for args in _docker_build_commands(step.get("run") or ""):
            if _stages_the_app_assets(args):
                contexts = [args[j + 1] for j, a in enumerate(args) if a == "--build-context"]
                found.append((i, "\n".join(contexts)))
    return found


def test_every_image_build_stages_the_pgwire_bundles_its_job_primed_or_restored():
    """REQ-294, REQ-1989 (amended 2026-11-24): an image build takes the pgwire bundles from the
    run's pgwire-bundles action (its cache, else the priming job's artifact) as the
    ``pgwire-bundles`` build context, never from Maven Central inside the build. Docker Image run
    48075348789 fetched every bundle's .sha256 and tarball from repo1.maven.org in its
    stage_assets step on a shared runner IP and was refused with HTTP 429. A job that restores
    needs the priming job; a job that primes sets up the project's Python first."""
    building: set[str] = set()
    for path in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        jobs = yaml.safe_load(path.read_text()).get("jobs") or {}
        for name, job in jobs.items():
            steps = job.get("steps") or []
            builds = _app_image_builds(steps)
            if not builds:
                continue
            building.add(path.name)
            where = f"{path.name}:{name}"
            primed = _pgwire_step(steps, "prime")
            restored = _pgwire_step(steps, "restore")
            assert len(primed + restored) == 1, where
            [bundles] = primed + restored
            needs = job.get("needs") or []
            if restored:
                assert "pgwire-bundles" in needs, where
            else:
                setup = [
                    i
                    for i, s in enumerate(steps)
                    if s.get("uses") == "./.github/actions/setup-python"
                ]
                assert setup and setup[0] < bundles, where
            for index, contexts in builds:
                assert bundles < index, where
                assert "pgwire-bundles=" in contexts, where
                assert "PROVISA_PGWIRE_BUNDLES" in contexts, where
    # Not vacuous: the workflows that build the app image are all found.
    assert {"docker-image.yml", "integration-suite-lanes.yml", "release-prebuilt.yml"} <= building


def test_the_pgwire_bundles_action_names_its_directory_for_an_image_build():
    """The action exports the directory an image build mounts as its pgwire-bundles context, and
    names the run's artifact by platform: release-prebuilt primes on an arm64 and an amd64 runner
    in one run, and a restore must never take the other platform's bundles."""
    action = yaml.safe_load((REPO / ".github/actions/pgwire-bundles/action.yml").read_text())
    assert "dir" in action["outputs"]
    steps = action["runs"]["steps"]
    [exported] = [s for s in steps if "PROVISA_PGWIRE_BUNDLES=" in (s.get("run") or "")]
    assert "GITHUB_ENV" in exported["run"]
    [upload] = [s for s in steps if s.get("uses") == "actions/upload-artifact@v4"]
    [download] = [s for s in steps if s.get("uses") == "actions/download-artifact@v4"]
    assert upload["with"]["name"] == download["with"]["name"]
    assert "runner.arch" in upload["with"]["name"] and "runner.os" in upload["with"]["name"]


def test_the_lane_workflow_restores_the_pgwire_bundles_before_its_prepare_script():
    lane = yaml.safe_load((REPO / LANE.removeprefix("./")).read_text())
    assert lane[True]["workflow_call"]["inputs"]["pgwire-bundles"]["default"] is False
    steps = lane["jobs"]["lane"]["steps"]
    [restored] = _pgwire_step(steps, "restore")
    assert steps[restored]["if"] == "inputs.pgwire-bundles"
    [prepare] = [i for i, s in enumerate(steps) if "inputs.prepare" in (s.get("run") or "")]
    assert restored < prepare


def test_the_pgwire_bundles_action_downloads_only_on_a_priming_miss():
    """The stager runs in the priming job, on a cache miss, and only there; a restoring job takes a
    missed cache from the run's artifact and checks every launcher either way."""
    action = yaml.safe_load((REPO / ".github/actions/pgwire-bundles/action.yml").read_text())
    steps = action["runs"]["steps"]
    [stage] = [s for s in steps if "stage_pgwire_bundles" in (s.get("run") or "")]
    assert stage["if"] == "inputs.phase != 'restore' && steps.restore.outputs.cache-hit != 'true'"
    [save] = [s for s in steps if s.get("uses") == "actions/cache/save@v4"]
    assert save["if"] == "steps.own.outputs.save == 'true'"
    [own] = [s for s in steps if s.get("id") == "own"]
    assert own["if"] == stage["if"]
    [restore] = [s for s in steps if s.get("uses") == "actions/cache/restore@v4"]
    assert restore["with"]["path"] == save["with"]["path"] == "~/.cache/provisa/runtime_deps"
    assert restore["with"]["key"] == save["with"]["key"]
    assert "steps.pins.outputs.key" in restore["with"]["key"]
    [download] = [s for s in steps if s.get("uses") == "actions/download-artifact@v4"]
    assert download["if"].startswith("inputs.phase == 'restore'")
    [verify] = [s for s in steps if s.get("name") == "Verify pgwire bundles"]
    assert "if" not in verify


_PGWIRE_PINS = """RELEASE_TAG = "engine-v1.0.0"
CONNECTOR_RELEASE: dict[str, str] = {"govdata": "engine-v1.1.0"}
BUNDLE_CONNECTOR: dict[str, str] = {"files": "file", "govdata": "govdata"}
"""


def _action_step_outputs(
    tmp_path: Path, action: str, step_id: str, pin_file: str, pins: str, env: dict[str, str]
) -> dict:
    """The outputs of a caching action's step, run in a checkout whose ``pin_file`` is ``pins``."""
    home = REPO / ".github/actions" / action
    steps = yaml.safe_load((home / "action.yml").read_text())["runs"]["steps"]
    [step] = [s for s in steps if s.get("id") == step_id]
    source = tmp_path / "checkout" / pin_file
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(pins)
    output = tmp_path / "output"
    output.write_text("")
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", step["run"]],
        check=True,
        cwd=tmp_path / "checkout",
        env={
            **os.environ,
            "GITHUB_ACTION_PATH": str(home),
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
            **env,
        },
    )
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def _own_step_env(tmp_path: Path, ref: str, pin_file: str, mains: str | None) -> dict[str, str]:
    """The environment of an `own` step on ``ref``, whose `gh` answers with main's ``pin_file``
    (``mains``), or refuses every call when it is None: main asks nobody."""
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir()
    if mains is None:
        gh.write_text("#!/usr/bin/env bash\nexit 1\n")
    else:
        held = tmp_path / "mains.py"
        held.write_text(mains)
        gh.write_text(
            "#!/usr/bin/env bash\n"
            f'[[ "$*" == *"repos/o/r/contents/{pin_file}?ref=main"* ]] && cat \'{held}\'\n'
        )
    gh.chmod(0o755)
    return {
        "PATH": f"{gh.parent}:{os.environ['PATH']}",
        "GITHUB_REF": ref,
        "GITHUB_REPOSITORY": "o/r",
    }


def _pgwire_step_outputs(tmp_path: Path, step_id: str, pins: str, env: dict[str, str]) -> dict:
    """The outputs of a pgwire-bundles step run in a checkout whose pgwire_bundles.py is ``pins``."""
    pin_file = "provisa/runtime_deps/pgwire_bundles.py"
    return _action_step_outputs(tmp_path, "pgwire-bundles", step_id, pin_file, pins, env)


@pytest.mark.parametrize(
    "old, new",
    [
        ('"engine-v1.0.0"', '"engine-v1.0.1"'),
        ('"engine-v1.1.0"', '"engine-v1.1.1"'),
        ('"files": "file"', '"files": "file", "splunk": "splunk"'),
    ],
    ids=["RELEASE_TAG", "CONNECTOR_RELEASE", "BUNDLE_CONNECTOR"],
)
def test_the_pgwire_bundles_key_moves_with_every_pin_a_bundle_is_fetched_at(tmp_path, old, new):
    before = _pgwire_step_outputs(tmp_path, "pins", _PGWIRE_PINS, {})
    after = _pgwire_step_outputs(tmp_path, "pins", _PGWIRE_PINS.replace(old, new), {})
    assert before["key"].startswith("pgwire-bundles-engine-v1.0.0-")
    assert "/engine-v1.1.0/pgwire-govdata/bin/pgwire-govdata" in before["launchers"]
    assert before["key"] != after["key"]


@pytest.mark.parametrize(
    "ref, mains_tag, saved",
    [
        ("refs/heads/main", None, "true"),
        ("refs/heads/fix/x", "engine-v1.0.0", "false"),
        ("refs/heads/fix/x", "engine-v0.9.0", "true"),
    ],
    ids=["main", "branch-with-mains-pins", "branch-with-its-own-pins"],
)
def test_a_branch_saves_the_pgwire_bundles_only_when_its_pins_differ_from_mains(
    tmp_path, ref, mains_tag, saved
):
    """REQ-294: main holds the entry every branch restores. Each branch that saved its own 1.3 GB
    copy under the same pins helped push main's entry out of the 10 GB store, and the next branch
    asked Maven Central for every bundle (UI E2E Core run 48903880409: HTTP 429)."""
    mains = mains_tag and _PGWIRE_PINS.replace("engine-v1.0.0", mains_tag)
    key = _pgwire_step_outputs(tmp_path, "pins", _PGWIRE_PINS, {})["key"]
    env = _own_step_env(tmp_path, ref, "provisa/runtime_deps/pgwire_bundles.py", mains)
    env["KEY"] = key
    assert _pgwire_step_outputs(tmp_path, "own", _PGWIRE_PINS, env) == {"save": saved}


def test_main_keeps_the_pgwire_bundles_every_branch_restores():
    """REQ-294: a run restores caches of its own ref and of main only. The entry is staged on main
    when the pins change, and restored every hour there, so GitHub evicts it last; for each
    platform a workflow primes on."""
    doc = yaml.safe_load((REPO / ".github/workflows/pgwire-bundle-cache.yml").read_text())
    on = doc[True]
    assert on["push"]["branches"] == ["main"]
    assert {
        "provisa/runtime_deps/pgwire_bundles.py",
        ".github/actions/pgwire-bundles/**",
    } <= set(on["push"]["paths"])
    [schedule] = on["schedule"]
    assert re.fullmatch(r"\d+ \* \* \* \*", schedule["cron"])
    [job] = [j for j in doc["jobs"].values() if _pgwire_step(j["steps"], "keep")]
    steps = job["steps"]
    [kept] = _pgwire_step(steps, "keep")
    [setup] = [i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/setup-python"]
    assert setup < kept
    assert job["runs-on"] == "${{ matrix.runner }}"
    priming = {
        j["runs-on"]
        for path in (REPO / ".github" / "workflows").glob("*.yml")
        for j in (yaml.safe_load(path.read_text()).get("jobs") or {}).values()
        if _pgwire_step(j.get("steps") or [], "prime")
    }
    assert set(job["strategy"]["matrix"]["runner"]) == priming
    # The kept entry is for the cache alone: no run artifact, which only a priming job's run needs.
    action = yaml.safe_load((REPO / ".github/actions/pgwire-bundles/action.yml").read_text())
    [upload] = [s for s in action["runs"]["steps"] if s.get("uses") == "actions/upload-artifact@v4"]
    assert upload["if"] == "inputs.phase == 'prime'"


def test_every_npm_package_installed_in_ci_carries_registry_fetch_retries():
    """An npm registry idle timeout (EIDLETIMEOUT) on one `npm ci` must not fail a release run: each
    package that is installed with `npm ci` commits an .npmrc with fetch retries and a fetch timeout."""
    for pkg in ("provisa-ui", "provisa-ui/graph-render"):
        rc = dict(
            line.split("=", 1)
            for line in (REPO / pkg / ".npmrc").read_text().splitlines()
            if line.strip() and not line.startswith("#")
        )
        assert int(rc["fetch-retries"]) >= 3, pkg
        assert int(rc["fetch-retry-mintimeout"]) > 0, pkg
        assert int(rc["fetch-retry-maxtimeout"]) >= int(rc["fetch-retry-mintimeout"]), pkg
        assert int(rc["fetch-timeout"]) >= 60000, pkg


def test_no_workflow_reaches_the_real_purview_service():
    """REQ-2119 (amended 2026-12-10): Purview is not tested against the real service. No workflow
    passes a Purview endpoint or account to a run, and the standing Purview cleanup workflow is
    gone; the Purview end-to-end test is kept out of every lane by its marker (run_lane.NO_CI_LANE)."""
    reaching = [w.name for w in WORKFLOWS if "purview" in w.read_text().lower()]
    assert not reaching, reaching
    assert not (REPO / ".github" / "workflows" / "purview-legacy-cleanup.yml").exists()


# ── the Rust crates' own tests (rust/test.sh, unit-tests.yml) ─────────────────


def _rust_crates_with_tests(rust: Path) -> set[str]:
    """Each crate under ``rust`` with a test of its own, by its directory."""
    crates = {
        path.parent.relative_to(rust).as_posix()
        for path in rust.rglob("Cargo.toml")
        if "target" not in path.relative_to(rust).parts
    }
    found = set()
    for source in rust.rglob("*.rs"):
        if "target" in source.relative_to(rust).parts:
            continue
        if re.search(r"^\s*#\[(tokio::)?test\b", source.read_text(), re.M):
            # A crate inside another's directory (rust/encoders/grpc) owns its own files.
            owner = next(
                d.relative_to(rust).as_posix()
                for d in source.parents
                if d.relative_to(rust).as_posix() in crates
            )
            found.add(owner)
    return found


def _rust_crates_tested(rust: Path) -> set[str]:
    """Each crate rust/test.sh runs when it is given none (REQ-2445): the workspace it tests with
    ``cargo test --workspace`` and its members, less the packages it excludes, and the packages it
    then names (``set --``)."""
    script = (rust / "test.sh").read_text()
    (workspace,) = re.findall(r'^cd "\$root/rust/(\S+)"$', script, re.M)
    (run,) = re.findall(r"cargo test --locked --workspace (.*)$", script, re.M)
    excluded = set(re.findall(r"--exclude (\S+)", run))
    (named,) = re.findall(r"^\s*set -- (.*)$", script, re.M)
    by_package = {
        tomllib.loads(path.read_text())["package"]["name"]: path.parent.relative_to(rust).as_posix()
        for path in rust.rglob("Cargo.toml")
        if "target" not in path.relative_to(rust).parts
        and "package" in tomllib.loads(path.read_text())
    }
    package_of = {crate: name for name, crate in by_package.items()}
    cargo = tomllib.loads((rust / workspace / "Cargo.toml").read_text())
    members = {workspace} | {
        (rust / workspace / member).resolve().relative_to(rust.resolve()).as_posix()
        for member in cargo["workspace"]["members"]
    }
    return {crate for crate in members if package_of[crate] not in excluded} | {
        by_package[name] for name in named.split()
    }


def test_every_rust_crate_with_tests_runs_them_in_a_job():
    rust = REPO / "rust"
    assert _rust_crates_with_tests(rust) - _rust_crates_tested(rust) == set()
    running = [
        (workflow, job)
        for workflow, job, body in _jobs()
        for step in body.get("steps") or []
        if re.search(r"(^|\s)rust/test\.sh$", step.get("run") or "", re.M)
    ]
    assert running == [("unit-tests.yml", "rust")]


def test_a_rust_crate_with_tests_that_is_in_no_job_is_named(tmp_path):
    for crate, source in {
        "a": "#[test]\nfn t() {}\n",
        "a/inner": "    #[tokio::test]\n    async fn t() {}\n",
        "ops/b": "#[test]\nfn t() {}\n",
        "ops/c": "#[test]\nfn t() {}\n",
        "quiet": "fn f() {}\n",
    }.items():
        (tmp_path / crate / "src").mkdir(parents=True)
        name = crate.replace("/", "_")
        (tmp_path / crate / "Cargo.toml").write_text(f"[package]\nname = '{name}'\n")
        (tmp_path / crate / "src" / "lib.rs").write_text(source)
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "Cargo.toml").write_text(
        "[workspace]\nmembers = ['../ops/b', '../ops/c']\n\n[package]\nname = 'root'\n"
    )
    (tmp_path / "test.sh").write_text(
        'cd "$root/rust/root"\n'
        "  cargo test --locked --workspace --no-fail-fast --exclude ops_c || failed+=(workspace)\n"
        "  set -- a\n"
    )
    assert _rust_crates_with_tests(tmp_path) - _rust_crates_tested(tmp_path) == {"a/inner", "ops/c"}


@pytest.mark.parametrize(
    ("source", "manifests", "ci", "failed"),
    [
        ("pub fn f() {}", "", True, ""),
        ("pub fn f() { let unread = 1; }", "", True, "workspace module chrono-tz"),
        ("pub fn f() {}", "warning: profiles for the non root package", True, "manifests"),
        ("pub fn f() { let unread = 1; }", "warning: profiles for the non root", False, ""),
    ],
)
def test_a_rust_warning_fails_the_ci_run_and_only_prints_in_a_local_one(
    tmp_path, source, manifests, ci, failed
):
    """rust/test.sh itself, with a cargo that compiles one source file as cargo has rustc do."""
    (tmp_path / "rust" / "encoders").mkdir(parents=True)
    script = tmp_path / "rust" / "test.sh"
    shutil.copy(REPO / "rust" / "test.sh", script)
    (tmp_path / "lib.rs").write_text(source + "\n")
    (tmp_path / "bin").mkdir()
    cargo = tmp_path / "bin" / "cargo"
    cargo.write_text(
        "#!/bin/bash\n"
        f'[ "$1" != metadata ] || {{ echo "{manifests}" >&2; exit 0; }}\n'
        f'exec rustc $RUSTFLAGS --crate-type lib --emit metadata --out-dir "{tmp_path}" "{tmp_path}/lib.rs"\n'
    )
    cargo.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "CI"} | ({"CI": "true"} if ci else {})
    env |= {"PATH": f"{cargo.parent}{os.pathsep}{env['PATH']}", "PYO3_PYTHON": sys.executable}
    done = subprocess.run([str(script)], env=env, capture_output=True, text=True)
    assert done.returncode == (1 if failed else 0), done.stderr
    assert ("unused variable: `unread`" in done.stderr) == ("unread" in source)
    assert re.findall(r"^rust tests failed in: (.*)$", done.stderr, re.M) == [failed] * bool(failed)


def test_the_rust_tests_run_on_the_wheels_toolchain_and_uvs_python():
    jobs = _workflow_jobs("unit-tests.yml")
    job = jobs["rust"]
    assert job["needs"] == "rust-changed"
    assert job["if"] == "needs.rust-changed.outputs.run == 'true'"
    (install,) = [s["run"] for s in job["steps"] if "rustup toolchain" in (s.get("run") or "")]
    wheel = _workflow_jobs("release-packages.yml")["build-provisa-wheel"]["steps"]
    assert install in [s.get("run") for s in wheel]
    (run,) = [s for s in job["steps"] if "rust/test.sh" in (s.get("run") or "")]
    assert run["env"]["RUSTUP_TOOLCHAIN"] in install
    assert "uv python find --no-project --managed-python 3.12" in run["run"]
    (changed,) = [s for s in jobs["rust-changed"]["steps"] if s.get("id") == "changed"]
    assert changed["run"] == 'scripts/ci/rust_changed.sh >> "$GITHUB_OUTPUT"'
    # Every night starts this workflow by a dispatch, which runs them whatever changed.
    assert '"unit-tests.yml",' in (REPO / "scripts" / "release_gate.py").read_text()


@pytest.mark.parametrize(
    ("event", "green", "touched", "run"),
    [
        ("workflow_dispatch", "", "docs/a.md", "true"),
        ("schedule", "base", "rust/pgwire/src/lib.rs", "true"),
        ("schedule", "base", ".github/workflows/unit-tests.yml", "true"),
        ("schedule", "base", "docs/a.md", "false"),
        ("schedule", "", "docs/a.md", "true"),  # no green run yet
        ("pull_request", "", "rust/pgwire/src/lib.rs", "true"),
        ("pull_request", "", "docs/a.md", "false"),
    ],
)
def test_the_rust_tests_run_when_rust_files_changed_since_the_last_green_run(
    tmp_path, event, green, touched, run
):
    """A scheduled run is compared with the newest green run's commit, two landings back here: a
    run between them was cancelled (one with nothing to test is) or red."""
    origin, work, fake = tmp_path / "origin", tmp_path / "work", tmp_path / "bin"

    def git(*args: str, cwd: Path = origin) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.test")
        done = subprocess.run(
            ["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    origin.mkdir()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    (origin / touched).parent.mkdir(parents=True)
    (origin / touched).write_text("x")
    git("add", ".")
    git("commit", "-q", "-m", "the change")
    git("commit", "-q", "--allow-empty", "-m", "a push after it")
    # As actions/checkout leaves it: the tip alone.
    git("clone", "-q", "--depth=1", origin.as_uri(), str(work), cwd=tmp_path)
    fake.mkdir()
    (fake / "gh").write_text(
        '#!/bin/sh\ncase "$*" in *"--branch main --status success"*) ;; *) exit 9 ;; esac\n'
        f'echo "{base if green else ""}"\n'
    )
    (fake / "gh").chmod(0o755)
    done = subprocess.run(
        [str(REPO / "scripts" / "ci" / "rust_changed.sh")],
        cwd=work,
        env={
            "PATH": f"{fake}:{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REF_NAME": "main",
            "PR_BASE": base if event == "pull_request" else "",
        },
        capture_output=True,
        text=True,
    )
    assert (done.returncode, done.stdout) == (0, f"run={run}\n"), done.stderr


# ── The unit suite runs on main on a schedule, when it is due (REQ-1989, REQ-1759) ─────────


def test_the_unit_suite_runs_on_main_every_three_hours_and_not_on_a_push():
    on = _workflow("unit-tests.yml")[True]
    assert set(on) == {"schedule", "pull_request", "workflow_dispatch"}
    [schedule] = on["schedule"]
    minute, rest = schedule["cron"].split(" ", 1)
    assert rest == "*/3 * * *" and 0 < int(minute) < 60  # off the hour


def test_no_unit_job_runs_before_the_suite_is_due():
    """A run with nothing to test cancels itself, so it ends as cancelled. Skipped jobs alone would
    end it as a success, which the release gate and rust_changed.sh take for a tested commit."""
    workflow = _workflow("unit-tests.yml")
    jobs = workflow["jobs"]
    due = jobs["due"]
    assert due["outputs"] == {"run": "${{ steps.due.outputs.run }}"}
    (step,) = [s for s in due["steps"] if s.get("id") == "due"]
    assert step["run"] == 'scripts/ci/unit_due.sh >> "$GITHUB_OUTPUT"'
    assert "if" not in due and "continue-on-error" not in step
    # The cancel is this job's alone; every other job keeps the workflow's read-only token.
    assert due["permissions"] == {"contents": "read", "actions": "write"}
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    assert [n for n, j in jobs.items() if "permissions" in j] == ["due"]
    for name in ("plan", "rust-toolchain", "collect", "rust-changed", "jdbc-driver"):
        assert jobs[name]["needs"] == "due", name
        assert jobs[name]["if"] == "needs.due.outputs.run == 'true'", name
    # Every other job waits for one of those, and none runs in a cancelled run.
    for name in set(jobs) - {"due"}:
        assert jobs[name].get("needs"), name
        assert "always()" not in str(jobs[name].get("if", "")), name


# gh over a list of main's runs, newest first. `run list` answers its own -q query, `api` counts a
# run's junit artifacts, and `run cancel` records the run it ends. GH_FAILS names a command that
# answers with an error.
_DUE_GH = """#!/usr/bin/env bash
set -euo pipefail
case "$*" in "$GH_FAILS"*) echo "HTTP 502" >&2; exit 1 ;; esac
case "$1 $2" in
  "run list")
    [[ "$*" == *"--workflow unit-tests.yml --branch main "* ]] || exit 9
    while [ "$1" != -q ]; do shift; done
    jq -r "$2" "$GH_RUNS" ;;
  "run cancel") echo "$3" > "$GH_CANCELLED"; echo "Request to cancel submitted" ;;
  "api "*)
    id=${2#*/runs/}
    jq -r --argjson id "${id%%/*}" '.[] | select(.databaseId == $id).junits' "$GH_RUNS" ;;
  *) exit 9 ;;
esac
"""


@pytest.fixture
def unit_due(tmp_path):
    """unit_due.sh at the tip of a clone as actions/checkout leaves it. ``changes`` is a commit
    each, oldest first, as {path: text, or None to remove it}; a run's ``at`` is how many of them
    its commit had. Answers the process and the run it cancelled."""
    origin, work, fake = tmp_path / "origin", tmp_path / "work", tmp_path / "bin"

    def git(*args: str, cwd: Path = origin) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.test")
        done = subprocess.run(
            ["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def due(changes, runs, event="schedule", fails="nothing", killed=True):
        origin.mkdir()
        git("init", "-q", "-b", "main")
        (origin / "code.py").write_text("x = 1\n" * 20)
        git("add", ".")
        git("commit", "-q", "-m", "base")
        shas = [git("rev-parse", "HEAD")]
        for change in changes:
            for name, text in change.items():
                path = origin / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.unlink() if text is None else path.write_text(text)
            git("add", "-A")
            git("commit", "-q", "-m", "a change")
            shas.append(git("rev-parse", "HEAD"))
        git("clone", "-q", "--depth=1", origin.as_uri(), str(work), cwd=tmp_path)
        usual = {"event": "schedule", "conclusion": "success", "junits": 28}
        listed = [
            usual | {"databaseId": 100 - n, "headSha": shas[r["at"]] if "at" in r else "f" * 40} | r
            for n, r in enumerate(runs)
        ]
        (tmp_path / "runs.json").write_text(json.dumps(listed))
        fake.mkdir()
        (fake / "gh").write_text(_DUE_GH)
        # The wait for the cancel: the runner ends the step in it, or it runs out.
        (fake / "sleep").write_text(f"#!/bin/sh\nexit {143 if killed else 0}\n")
        for tool in fake.iterdir():
            tool.chmod(0o755)
        cancelled = tmp_path / "cancelled"
        done = subprocess.run(
            [str(REPO / "scripts" / "ci" / "unit_due.sh")],
            cwd=work,
            env={
                "PATH": f"{fake}:{os.environ['PATH']}",
                "GITHUB_REPOSITORY": "o/r",
                "GITHUB_EVENT_NAME": event,
                "GITHUB_REF_NAME": "main",
                "GITHUB_RUN_ID": "777",
                "GH_RUNS": str(tmp_path / "runs.json"),
                "GH_CANCELLED": str(cancelled),
                "GH_FAILS": fails,
            },
            capture_output=True,
            text=True,
        )
        return done, cancelled.read_text().strip() if cancelled.exists() else None

    return due


_DOCS = {"docs/arch/a.yaml": "a", "provisa/README.md": "b", "mkdocs.yml": "c", "docs/é.png": "d"}
_CODE = {"provisa/a.py": "a"}


@pytest.mark.parametrize("conclusion", ["success", "failure"])
@pytest.mark.parametrize("changes", [[_CODE, _DOCS], [_CODE]], ids=["documentation", "nothing"])
def test_a_scheduled_unit_run_with_only_documentation_to_test_ends_as_cancelled(
    unit_due, changes, conclusion
):
    done, cancelled = unit_due(changes, [{"at": 1, "conclusion": conclusion}])
    assert cancelled == "777", done.stderr
    # The runner ends the step: it never answers, so no later job has its run=true.
    assert done.returncode != 0 and done.stdout == ""


@pytest.mark.parametrize(
    ("changes", "runs"),
    [
        pytest.param([_DOCS | _CODE], [{"at": 0}], id="mixed"),
        pytest.param([_CODE, _DOCS], [{"at": 0}], id="code-then-documentation"),
        pytest.param([{"sub/mkdocs.yml": "a"}], [{"at": 0}], id="another-mkdocs"),
        pytest.param([{"provisa/docs/a.py": "a"}], [{"at": 0}], id="code-under-a-docs-package"),
        pytest.param(
            [{"code.py": None, "docs/code.py": "x = 1\n" * 20}],
            [{"at": 0}],
            id="code-moved-into-docs",
        ),
        pytest.param([_DOCS], [], id="no-earlier-run"),
        pytest.param([_DOCS], [{"at": 0, "conclusion": ""}], id="only-a-run-still-going"),
        pytest.param(
            [_CODE, _DOCS],
            [{"at": 1, "conclusion": "cancelled", "junits": 0}, {"at": 0}],
            id="a-run-that-ended-itself-is-no-tested-one",
        ),
        pytest.param(
            [_CODE, _DOCS],
            [{"at": 1, "conclusion": "failure", "junits": 0}, {"at": 0}],
            id="a-run-that-ended-before-its-tests",
        ),
        pytest.param(
            [_CODE, _DOCS],
            [{"at": 1, "event": "pull_request"}, {"at": 0}],
            id="a-forks-main",
        ),
        pytest.param([_DOCS], [{}], id="a-commit-that-cannot-be-fetched"),
    ],
)
def test_a_scheduled_unit_run_with_something_to_test_runs(unit_due, changes, runs):
    done, cancelled = unit_due(changes, runs)
    assert (done.returncode, done.stdout, cancelled) == (0, "run=true\n", None), done.stderr


@pytest.mark.parametrize("fails", ["run list", "api", "run cancel"])
def test_a_scheduled_unit_run_github_does_not_answer_runs(unit_due, fails):
    done, cancelled = unit_due([_DOCS], [{"at": 0}], fails=fails)
    assert (done.returncode, done.stdout, cancelled) == (0, "run=true\n", None), done.stderr


def test_a_unit_run_whose_cancel_never_arrives_runs_the_suite(unit_due):
    """It may not go on to end as a success with no test run."""
    done, cancelled = unit_due([_DOCS], [{"at": 0}], killed=False)
    assert (done.returncode, done.stdout, cancelled) == (0, "run=true\n", "777"), done.stderr


@pytest.mark.parametrize("event", ["workflow_dispatch", "pull_request"])
def test_a_unit_run_asked_for_by_hand_or_by_a_pull_request_always_runs(unit_due, event):
    done, cancelled = unit_due([_DOCS], [{"at": 0}], event=event)
    assert (done.returncode, done.stdout, cancelled) == (0, "run=true\n", None), done.stderr


# ── A fixed lane's recorded time leaves room in its budget (REQ-1989) ─────────


@pytest.fixture
def lane_runner():
    spec = importlib.util.spec_from_file_location(
        "run_lane", REPO / "scripts" / "ci" / "run_lane.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_lane"] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


def test_no_fixed_lanes_recorded_time_passes_80_percent_of_its_budget(lane_runner):
    """The isolated lane spent its 60 minutes with 228 of its 229 tests run and went red with
    nothing failing (release 520, run 51362336062)."""
    assert lane_runner.FIXED_SHARE == 0.8
    assert not lane_runner.overfull(), "\n".join(lane_runner.overfull())


def test_a_fixed_lane_over_80_percent_of_its_budget_is_named(lane_runner, monkeypatch, tmp_path):
    """kafka's budget is 60 minutes: 80 percent is 48, five of them the session's start."""
    recorded = json.loads(lane_runner.DURATIONS.read_text())
    files = lane_runner.lane_files("kafka")
    durations = tmp_path / "seconds.json"
    monkeypatch.setattr(lane_runner, "DURATIONS", durations)
    at_the_line = 43 * 60 / len(files)
    durations.write_text(json.dumps({**recorded, "kafka": dict.fromkeys(files, at_the_line - 1)}))
    assert not [line for line in lane_runner.overfull() if line.startswith("kafka:")]
    durations.write_text(json.dumps({**recorded, "kafka": dict.fromkeys(files, at_the_line + 1)}))
    [line] = [line for line in lane_runner.overfull() if line.startswith("kafka:")]
    assert "over 80% of its 60-minute budget" in line


def test_a_fixed_lane_with_no_recorded_time_is_named(lane_runner, monkeypatch, tmp_path):
    recorded = json.loads(lane_runner.DURATIONS.read_text())
    del recorded["neo4j"]
    durations = tmp_path / "seconds.json"
    durations.write_text(json.dumps(recorded))
    monkeypatch.setattr(lane_runner, "DURATIONS", durations)
    assert "neo4j: no recorded time in seconds.json" in lane_runner.overfull()


def _gha_layer_caches(text: str) -> list[str]:
    """The lines of a workflow or action that put image layers in the Actions cache (a buildx
    cache-from or cache-to of type=gha, in a `with:` value or a `run:` script). A YAML comment is
    skipped: it may name what it refuses."""
    return [
        line.strip()
        for line in text.splitlines()
        if not line.lstrip().startswith("#") and re.search(r"\btype=gha\b", line.split(" #")[0])
    ]


def test_the_guard_finds_a_gha_layer_cache_and_skips_a_comment():
    assert _gha_layer_caches("    cache-to: type=gha,scope=x,mode=max\n") == [
        "cache-to: type=gha,scope=x,mode=max"
    ]
    assert _gha_layer_caches("  run: docker buildx build --cache-from type=gha .\n") == [
        "run: docker buildx build --cache-from type=gha ."
    ]
    assert _gha_layer_caches("    # no type=gha layer cache here\n") == []
    assert _gha_layer_caches("    cache-to: type=registry,ref=r  # not type=gha\n") == []


def test_no_workflow_or_action_keeps_image_layers_in_the_actions_cache():
    """REQ-1989: no Docker image layers in the Actions cache, on any branch. The cluster lane's
    type=gha cache (mode=max) was 4.49 GB of a 10 GB store that stood at 10.39 GB on 2026-12-24,
    so other entries were evicted; and it never hit, a dispatched branch reading only its own
    ref's entries and main's (release 522 run 51885713219 and nightly run 51940760688: no layer
    CACHED, 689 s and 736 s spent writing the cache)."""
    found = [
        f"{path.relative_to(REPO)}: {line}"
        for path in [*WORKFLOWS, *ACTIONS]
        for line in _gha_layer_caches(path.read_text())
    ]
    assert found == []


def test_the_type_check_states_its_heap():
    """Lint run 52962630879 (main, c3ac19bf87) ended in exit 250: Node's default heap on the runner
    is 4 GB and pyright ran out of it, with no type error. The step names a larger limit."""
    steps = [step for _, step in _steps() if (step.get("run") or "").strip() == "uv run pyright"]
    assert len(steps) == 1
    options = (steps[0].get("env") or {}).get("NODE_OPTIONS", "")
    limit = re.search(r"--max-old-space-size=(\d+)", options)
    assert limit is not None, f"NODE_OPTIONS of the pyright step: {options!r}"
    assert int(limit[1]) >= 6144
