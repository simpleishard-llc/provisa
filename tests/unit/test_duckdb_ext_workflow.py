# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1e7a52-90d4-4b6f-8e2a-d5f04b9c1a67
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""build-duckdb-extensions.yml publishes provisa-duckdb-ext as one platform-tagged wheel per mirrored
platform, each holding only that platform's extensions (maintainer decision 2026-11-06). The wheels
are attached to the release draft under the publish input; PyPI gets them from build-dmg.yml's
publish-pypi (this workflow is also a reusable one, and PyPI refuses a reusable workflow's token)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "build-duckdb-extensions.yml"


def _collect():
    spec = importlib.util.spec_from_file_location(
        "duckdb_ext_collect_wf", REPO / "packaging/duckdb-ext/collect.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["duckdb_ext_collect_wf"] = module
    spec.loader.exec_module(module)
    return module


def _jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _steps(job: str) -> dict[str, dict]:
    return {step["name"]: step for step in _jobs()[job]["steps"] if "name" in step}


def _names(job: str) -> list[str]:
    return [step.get("name", "") for step in _jobs()[job]["steps"]]


def test_a_wheel_per_mirrored_platform_each_tagged_for_it():
    # The packaging's platforms are exactly the mirror matrix's, each with its own wheel tag.
    labels = {leg["label"] for leg in _jobs()["mirror"]["strategy"]["matrix"]["include"]}
    platforms = _collect().PLATFORMS
    assert set(platforms) == labels
    assert {tag for _plat, tag in platforms.values()} == {
        "macosx_11_0_arm64",
        "manylinux_2_28_x86_64",
        "manylinux_2_28_aarch64",
        "win_amd64",
    }


def test_the_published_platforms_are_exactly_the_four_supported():
    # REQ-294 (amended 2026-11-10, LINUX ARM64 IS FULLY SUPPORTED): macOS arm64, Linux x86_64, Linux
    # arm64 and Windows x86_64; the release builds, publishes and probes every one of them.
    legs = _jobs()["mirror"]["strategy"]["matrix"]["include"]
    assert {(leg["label"], leg["runner"]) for leg in legs} == {
        ("osx-arm64", "macos-15"),
        ("linux-x64", "ubuntu-22.04"),
        ("linux-arm64", "ubuntu-22.04-arm"),
        ("windows-x64", "windows-latest"),
    }
    assert {plat for plat, _tag in _collect().PLATFORMS.values()} == {
        "osx_arm64",
        "linux_amd64",
        "linux_arm64",
        "windows_amd64",
    }


def test_the_duckdb_platforms_are_the_ones_pgwire_bundles_are_published_for():
    # Both halves of the release cover the same four platforms (REQ-294): no platform gets the
    # DuckDB extensions without the pgwire connectors, or the reverse. The bundles themselves are
    # published by the calcite engine release; BUNDLE_VARIANTS is the set Provisa reads.
    from provisa.runtime_deps.pgwire_bundles import BUNDLE_VARIANTS

    as_bundle_variant = {
        "osx_arm64": "macos-arm64",
        "linux_amd64": "linux-x86_64",
        "linux_arm64": "linux-aarch64",
        "windows_amd64": "windows-x86_64",
    }
    duckdb = {as_bundle_variant[plat] for plat, _tag in _collect().PLATFORMS.values()}
    assert duckdb == set(BUNDLE_VARIANTS.values())


def test_the_wheel_job_builds_each_platform_alone_and_retags_it():
    run = _steps("wheel")["Build one wheel per platform"]["run"]
    # Every platform: the script builds every label collect.py knows when it is named none.
    assert "bash scripts/ci/build_duckdb_ext_wheels.sh mirror-extracted dist-ext\n" in run
    script = (REPO / "scripts/ci/build_duckdb_ext_wheels.sh").read_text()
    assert 'set -- $(python "$collect" labels)' in script
    assert 'for label in "$@"; do' in script
    assert 'python "$collect" collect "$mirror" "$label" "$part"' in script
    # One project, split across version parts: each part builds a wheel per platform (REQ-294).
    assert 'for part in $(python "$collect" parts); do' in script
    assert 'python "$collect" set-version "$part"' in script
    # A previous platform's blobs in setuptools' build dir would ride along in the next wheel.
    assert "rm -rf packaging/duckdb-ext/build packaging/duckdb-ext/*.egg-info" in script
    assert "python -m build --wheel --outdir" in script
    assert "--sdist" not in script  # an sdist would carry every platform's blobs again
    assert 'python "$collect" wheel-tag "$label"' in script
    assert "python -m wheel tags --remove" in script
    # The per-part version is the build's, not the checkout's.
    assert 'trap \'cp "$saved" "$pyproject"' in script


def test_the_wheel_job_runs_when_the_patched_jobs_are_skipped():
    # Without patched_extensions the patched jobs are skipped, and a job with no `if` is skipped
    # with any skipped job upstream of it: runs 46261300959..46272699526 mirrored every platform
    # and built no wheel, so no 0.4.0 wheel could reach a release.
    jobs = _jobs()
    assert jobs["wheel"]["needs"] == "mirror"
    condition = jobs["wheel"]["if"]
    assert "!cancelled()" in condition
    assert "needs.mirror.result == 'success'" in condition


def test_each_wheels_size_is_checked_before_attaching():
    steps = _steps("wheel")
    check = "Check each wheel is under PyPI's 100 MB limit"
    assert steps[check]["run"] == "python packaging/duckdb-ext/collect.py check-wheels dist-ext"
    names = _names("wheel")
    assert names.index("Build one wheel per platform") < names.index(check)
    assert names.index(check) < names.index(
        "Attach the wheels, SBOM and CVE report to the draft release"
    )


def test_the_wheels_are_attached_here_and_published_to_pypi_by_the_orchestrator():
    job = _jobs()["wheel"]
    assert "id-token" not in job["permissions"]
    assert all(
        "pypi-publish" not in line
        for line in WORKFLOW.read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    attach = _steps("wheel")["Attach the wheels, SBOM and CVE report to the draft release"]
    assert attach["uses"] == "./.github/actions/attach-release-assets"
    assert attach["if"] == "inputs.publish"
    assert "dist-ext/provisa_duckdb_ext-*.whl" in attach["with"]["files"]
    assert "provisa-duckdb-ext" in (REPO / "packaging/duckdb-ext/pyproject.toml").read_text()
    # The "Upload wheels" artifact is kept on a release too: the release's run (release-prebuilt
    # calls this workflow) is where build-dmg.yml's publish-pypi takes the wheels from.
    upload = _steps("wheel")["Upload wheels"]
    assert "if" not in upload and upload["with"]["name"] == "provisa-duckdb-ext-wheels"
    orchestrator = yaml.safe_load((WORKFLOW.parent / "build-dmg.yml").read_text())["jobs"]
    # REQ-1989 (amended 2026-12-08, PUBLISH ONLY WHAT PASSED): the wheels with their recorded SHA-256.
    [download] = [
        s
        for s in orchestrator["publish-pypi"]["steps"]
        if s.get("uses") == "actions/download-artifact@v4"
    ]
    sums = _steps("wheel")["Upload the files' SHA-256"]
    assert "if" not in sums and sums["with"]["name"] == "provisa-duckdb-ext-wheels-sha256"
    staged = download["with"]["pattern"].strip("{}").split(",")
    assert "provisa-duckdb-ext-wheels" in staged
    assert "provisa-duckdb-ext-wheels-sha256" in staged


def test_the_mirror_carries_every_extension_and_crypto_first():
    steps = _steps("mirror")
    run = steps["Mirror + prove-load DuckDB extensions"]["run"]
    assert run.startswith("uv run --no-sync python scripts/ci/mirror_duckdb_extensions.py ")
    assert _collect().PRIORITY[0] == "crypto"


def test_ci_stages_the_patched_extensions_from_their_pins_release_before_the_rest():
    # The part that carries them is on the package index only once a release uploads it (REQ-1989):
    # a branch that moves the pin is tested before that.
    action = yaml.safe_load(
        (REPO / ".github" / "actions" / "setup-python" / "action.yml").read_text()
    )
    (stage,) = [s for s in action["runs"]["steps"] if s.get("name") == "Stage DuckDB extensions"]
    patched = "uv run --no-sync python scripts/ci/stage_patched_extensions.py"
    rest = "uv run --no-sync python scripts/stage_duckdb_extensions.py"
    assert [line.strip() for line in stage["run"].splitlines()] == [patched, rest]
    nixos = [
        line.strip()
        for line in (REPO / ".github" / "workflows" / "nixos.yml").read_text().splitlines()
    ]
    at = [i for i, line in enumerate(nixos) if line == rest]
    assert at and all(nixos[i - 1] == patched for i in at)


def test_the_release_and_its_locator_name_the_same_version_and_nothing_pins_a_part():
    # REQ-294: the stage command fetches every part with pip download; no install depends on one.
    import re
    import tomllib

    from provisa.federation.duckdb_extensions import EXT_PACKAGE_RELEASE

    package = tomllib.loads((REPO / "packaging/duckdb-ext/pyproject.toml").read_text())
    assert package["project"]["version"] == EXT_PACKAGE_RELEASE
    init = (REPO / "packaging/duckdb-ext/provisa_duckdb_ext/__init__.py").read_text()
    assert re.search(rf'^__version__ = "{re.escape(EXT_PACKAGE_RELEASE)}"$', init, re.MULTILINE)
    root = (REPO / "pyproject.toml").read_text()
    assert '"provisa-duckdb-ext' not in root


def test_each_patched_extension_is_published_by_one_call_of_the_shared_release_action():
    jobs = _jobs()
    names = (
        __import__("subprocess")
        .run(
            [sys.executable, str(REPO / "packaging/duckdb-ext/patched_extensions.py"), "names"],
            check=True,
            capture_output=True,
            text=True,
        )
        .stdout.split()
    )
    assert jobs["patched-publish"]["strategy"]["matrix"]["extension"] == names
    assert jobs["patched-build"]["strategy"]["matrix"]["extension"] == names
    publish = [s for s in jobs["patched-publish"]["steps"] if "ensure-release" in s.get("uses", "")]
    assert len(publish) == 1
    with_ = publish[0]["with"]
    assert with_["prerelease"] == "true"
    assert with_["draft"] == "false"
    assert with_["fail-if-exists"] == "true"
    assert with_["target"] == "${{ github.sha }}"
    assert with_["files"] == "dist-patched/${{ matrix.extension }}/*"
    assert "gh release create" not in WORKFLOW.read_text()
    assert jobs["mirror"]["needs"] == "patched-publish"
