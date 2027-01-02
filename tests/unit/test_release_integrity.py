# Copyright (c) 2026 Kenneth Stott
# Canary: 6c0b2a95-4d38-4e17-9a52-8f1e3d70b264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1175: GitHub Release integrity (never partial).

Validates that the build-dmg workflow ensures a release can only be published
in a complete state (all installers attached). The release is created as a
DRAFT by ensure-release and remains draft until build-dmg's publish-release
job verifies every installer is present and undrafts it. This prevents a
partial release from being published when a sibling workflow succeeds but
build-dmg fails.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import re
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]


def test_ensure_release_action_creates_draft():
    """Ensure release action must create the release as a DRAFT (--draft flag)."""
    action_file = _ROOT / ".github" / "actions" / "ensure-release" / "action.yml"
    content = action_file.read_text()
    assert "--draft" in content, "ensure-release action must create releases as DRAFT"


_WORKFLOWS = _ROOT / ".github" / "workflows"

#: The provisa-pg-ext distributions attached and published (REQ-898, amended 2026-12-07): the
#: PostgreSQL 16 project and each provisa-pg-ext-pg<major>.
_PG_EXT_WHEELS = ("dist-pg-ext/provisa_pg_ext-*.whl", "dist-pg-ext/provisa_pg_ext_pg*-*.whl")

# The release is an orchestrator (build-dmg.yml) and its legs; publish-release is a job of the
# last leg, which the orchestrator starts only after every other leg has succeeded.
_LEGS = {
    # The provisa-python-runtime wheels: the Windows installer's, and PyPI's after every leg.
    "python-runtime": "release-python-runtime.yml",
    "prebuilt": "release-prebuilt.yml",
    "packages": "release-packages.yml",
    "macos": "release-macos.yml",
    "windows": "release-windows.yml",
    "linux": "release-linux.yml",
    "publish": "release-publish.yml",
}
# PyPI's own jobs are the orchestrator's: PyPI trusted publishing does not accept a token issued
# to a reusable workflow (pypa/gh-action-pypi-publish#166), which every leg is. Every Python package
# goes to PyPI (maintainer 2026-12-01: `pip install provisa` pulls only from PyPI).
_PYPI = (
    "publish-pypi",
    "publish-python-runtime-pypi",
    "publish-spacy-model-pypi",
    "publish-provisa-pypi",
)
#: REQ-1989: the orchestrator's first job. It refuses a version that is not a release tag, and every
#: other job reaches it through its needs (checked transitively, not listed in each job's needs).
_VERSION_CHECK = "version-check"
#: What the publish jobs upload: this run's builds, or (publish_from_run) an earlier run's, which it
#: checks built this version with every build leg and the install test green (REQ-1989). Every
#: publication needs it; it builds only the spaCy model, rebuilt for an earlier run's publication.
_SOURCE = "publish-source"
#: REQ-1989 (amended 2026-12-17): where each leg built in a run that builds only some legs takes
#: the artifacts of a leg it reads and that run does not build.
_LEG_INPUTS = "leg-inputs"
#: REQ-1989 (amended 2026-12-17): a release publishing earlier runs' builds creates the draft and
#: attaches their assets here, before any publication; every publication needs it.
_ATTACH_FROM_RUN = "attach-from-run"
#: What the packages leg attaches and signs only on a release, for a release of a dry run's packages.
_ATTACH_RECORDS = "attach-records"
#: REQ-1989: the extension packages' files the dry runs built, attached before attach-from-run
#: checks the draft (test_release_extensions_from_dry_run.py).
_ATTACH_EXTENSIONS = "attach-extensions"
#: The workflow it calls, which is also dispatched by hand for a release whose tag holds a
#: build-dmg.yml that attaches nothing (518, REQ-1989 amended 2026-12-17).
_ATTACH_WORKFLOW = {_ATTACH_FROM_RUN: "release-attach-from-run.yml"}
#: PyPI allows one pending trusted publisher per repo+workflow+environment; `pypi` is
#: provisa-pyspark's, so provisa-python-runtime's and provisa-spacy-en-core-web-sm's jobs have their own.
_PYPI_ENV = {
    "publish-python-runtime-pypi": "pypi-python-runtime",
    "publish-spacy-model-pypi": "pypi-spacy-model",
}
#: REQ-2269: the install test, a leg that runs on a dry run and on a release alike. It builds and
#: publishes nothing. REQ-1989 (amended 2026-12-08, PUBLISH ONLY WHAT PASSED): every PyPI job, and
#: the undraft, needs it green, and the PyPI jobs upload the very files it installed.
_INSTALL_TEST = {"install-host": "release-install-host.yml"}
#: REQ-1989 (amended 2026-12-08): what every PyPI job of the orchestrator needs green -- the install
#: test and the release's full set (the orchestrator's full-set job, scripts/release_gate.py).
_PUBLISH_GATES = {"install-host", "full-set"}
#: REQ-2006: the orchestrator's other publication, the demo image a leg (prebuilt) built and kept
#: in the run.
_IMAGE_PUSHES = ("publish-demo-image",)
#: REQ-2071: provisa pins provisa-notebook at its own version, so the server goes up after it.
_PYPI_AFTER: dict[str, set[str]] = {"publish-provisa-pypi": {"publish-pypi"}}

#: What leaves the run: a PyPI upload, a release attachment or undraft, an image push -- by
#: docker, oras, skopeo or crane, or by `provisa connector` (`push`, or a `build`/`rebuild`, which
#: pushes unless it writes an OCI layout), and any registry sign-in, which is only for a push.
_PUBLISHES = re.compile(
    r"pypi-publish|softprops/action-gh-release|gh release edit|twine upload"
    r"|docker push|oras push|oras cp|skopeo copy|crane push|crane copy"
    r"|provisa connector push|--registry-password-env|docker/login-action|actions/deploy-pages"
)
_CONNECTOR_BUILD = re.compile(r"provisa connector (build|rebuild)\b")


def _publishes(step: dict) -> bool:
    """Whether a workflow step sends anything out of the run."""
    text = f"{step.get('uses') or ''}\n{step.get('run') or ''}"
    if _PUBLISHES.search(text) or (step.get("with") or {}).get("push") is not None:
        return True
    return bool(_CONNECTOR_BUILD.search(text)) and "--oci-layout" not in text


def _load(name: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / name).read_text())


def _publish_job() -> dict:
    return _load("release-publish.yml")["jobs"]["publish-release"]


def test_build_dmg_publish_job_exists():
    """The release has a publish-release job, in the leg the orchestrator calls `publish`."""
    orchestrator = _load("build-dmg.yml")["jobs"]
    assert {job: body["uses"] for job, body in orchestrator.items() if "uses" in body} == {
        job: f"./.github/workflows/{leg}"
        for job, leg in {**_LEGS, **_INSTALL_TEST, **_ATTACH_WORKFLOW}.items()
    }
    assert set(orchestrator) == (
        {_VERSION_CHECK, _SOURCE, _LEG_INPUTS, _ATTACH_FROM_RUN, _ATTACH_RECORDS}
        | {_ATTACH_EXTENSIONS}
        | set(_LEGS)
        | _PUBLISH_GATES
        | set(_PYPI)
        | set(_IMAGE_PUSHES)
    )
    assert "publish-release" in _load("release-publish.yml")["jobs"]


def test_the_install_test_runs_on_a_release_too_and_publishes_nothing():
    """REQ-1989 (amended 2026-12-08): the install test runs on a release as on a dry run -- none
    of its jobs is skipped on publish, or the PyPI jobs' gate on it would pass a leg whose jobs all
    skipped -- and it sends nothing out of the run. Every PyPI job and the undraft need it."""
    orchestrator = _load("build-dmg.yml")["jobs"]
    for leg, name in _INSTALL_TEST.items():
        assert "publish" not in orchestrator[leg]["with"], leg
        workflow = _load(name)
        assert "publish" not in workflow[True]["workflow_call"]["inputs"], name
        for job, body in workflow["jobs"].items():
            assert "publish" not in str(body.get("if", "")), (leg, job)
            assert not any(_publishes(step) for step in body.get("steps") or []), (leg, job)
        for job in (*_PYPI, "publish"):
            assert leg in orchestrator[job]["needs"], job


def _needs_transitively(jobs: dict, job: str) -> set[str]:
    """Every job `job` reaches through its needs, directly or not."""

    def needs(name: str) -> list[str]:
        declared = jobs[name].get("needs") or []
        return [declared] if isinstance(declared, str) else list(declared)

    seen: set[str] = set()
    pending = needs(job)
    while pending:
        need = pending.pop()
        if need not in seen:
            seen.add(need)
            pending.extend(needs(need))
    return seen


def test_every_orchestrator_job_reaches_the_version_check():
    """REQ-1989: the version check runs first and needs nothing; every other job of the
    orchestrator reaches it through its needs, so a version that is not a release tag stops the
    run before any leg starts."""
    orchestrator = _load("build-dmg.yml")["jobs"]
    assert not orchestrator[_VERSION_CHECK].get("needs")
    for job in set(orchestrator) - {_VERSION_CHECK}:
        assert _VERSION_CHECK in _needs_transitively(orchestrator, job), job


def test_build_dmg_publish_job_depends_on_all_builds():
    """Publishing waits for every build: the orchestrator's `publish` job needs every other leg,
    and each build job is a job of one of those legs."""
    orchestrator = _load("build-dmg.yml")["jobs"]
    assert set(orchestrator["publish"]["needs"]) == (
        (set(_LEGS) - {"publish"})
        | _PUBLISH_GATES
        | set(_PYPI)
        | set(_IMAGE_PUSHES)
        | {_SOURCE, _ATTACH_EXTENSIONS, _ATTACH_FROM_RUN, _ATTACH_RECORDS}
    )
    for push in _IMAGE_PUSHES:
        assert set(orchestrator[push]["needs"]) == (
            (set(_LEGS) - {"publish"}) | {"full-set", _SOURCE, _ATTACH_FROM_RUN}
        ), push
    for job in _PYPI:
        assert set(orchestrator[job]["needs"]) == (
            (set(_LEGS) - {"publish"})
            | _PUBLISH_GATES
            | {_SOURCE, _ATTACH_FROM_RUN}
            | _PYPI_AFTER.get(job, set())
        ), job
    built = {job for leg in set(_LEGS) - {"publish"} for job in _load(_LEGS[leg])["jobs"]}
    required = {
        "build-macos-core",
        "package-compose-tree",
        "build-linux",
        "build-windows-core",
        "build-windows-container",
        "build-jdbc",
        "build-python-client",
        "package-trino-tier-images",
        "package-obs-images",
        "package-demo-images",
        "package-core-images",
        "package-core-images-amd64",
        "package-plugins",
        # The server wheel too (v0.1.0-alpha.478 was undrafted while its job had failed).
        "build-provisa-wheel",
        "package-python-runtime",
    }
    assert required <= built, f"no leg builds: {required - built}"
    # A leg that reads another leg's artifacts starts after it, and after the job that says which
    # run it reads them from when that leg is not built in this one (REQ-1989, amended 2026-12-17).
    for leg in ("macos", "linux"):
        assert orchestrator[leg]["needs"] == [_VERSION_CHECK, _LEG_INPUTS, "prebuilt"]
    assert orchestrator["windows"]["needs"] == [
        _VERSION_CHECK,
        _LEG_INPUTS,
        "prebuilt",
        "python-runtime",
    ]
    for leg in ("python-runtime", "prebuilt", "packages"):
        assert orchestrator[leg]["needs"] == _VERSION_CHECK
    # Inside the last leg the undraft follows the engine and zaychik images (518 was published
    # without its engine image); the engine image reads its plugins tarball from the draft.
    leg = _load("release-publish.yml")["jobs"]
    assert {"publish-engine-image", "publish-zaychik-image"} <= set(leg["publish-release"]["needs"])
    assert "publish-release" not in leg["publish-engine-image"]["needs"]


def test_sibling_workflows_use_gh_release_upload_clobber():
    """Sibling workflows (duckdb, pg, exports) must use gh release upload --clobber."""
    for workflow_name in (
        "build-duckdb-extensions.yml",
        "build-pg-extensions.yml",
        "release-exports.yml",
    ):
        content = (_ROOT / ".github" / "workflows" / workflow_name).read_text()
        # Verify the workflow uses gh release upload with clobber (read raw, not parsed)
        assert "gh release upload" in content and "--clobber" in content, (
            f"{workflow_name} must use 'gh release upload --clobber' to upload without draft/prerelease flipping"
        )


_ATTACH = "./.github/actions/attach-release-assets"

#: Every release asset, by the job that builds it: the metadata outputs (or file names) its attach
#: step names. That job attaches it to the draft itself; nothing copies it there later.
_ASSETS: dict[tuple[str, str], tuple[str, ...]] = {
    ("release-prebuilt.yml", "package-plugins"): ("outputs.plugins_name",),
    ("release-prebuilt.yml", "pull-images-core"): ("outputs.trino_image_name",),
    ("release-prebuilt.yml", "pull-images-core-amd64"): ("outputs.trino_image_amd64_name",),
    ("release-prebuilt.yml", "package-trino-tier-images"): ("outputs.trino_tier_images_name",),
    ("release-prebuilt.yml", "package-obs-images"): ("outputs.obs_images_name",),
    ("release-prebuilt.yml", "package-demo-images"): ("outputs.demo_images_name",),
    # The core images: one asset per image (parts for a large one) and the manifest listing them.
    ("release-prebuilt.yml", "package-core-images"): ("core-assets-arm64/*",),
    ("release-prebuilt.yml", "package-core-images-amd64"): ("core-assets-amd64/*",),
    # The DMG is notarized after its build: the notarize workflow's job attaches it
    # (tests/unit/test_notarize_workflow.py).
    ("release-macos.yml", "package-compose-tree"): ("outputs.compose_name",),
    ("release-windows.yml", "build-windows-core"): ("outputs.windows_name",),
    ("release-windows.yml", "build-windows-container"): ("outputs.windows_container_name",),
    ("release-linux.yml", "build-linux"): ("outputs.linux_name",),
    ("release-packages.yml", "build-jdbc"): (
        "outputs.jdbc_name",
        "provisa-jdbc-sbom.cdx.json",
        "provisa-jdbc-cve-report.json",
    ),
    ("release-packages.yml", "build-provisa-wheel"): ("dist/provisa-*.whl",),
    ("release-packages.yml", "build-python-client"): (
        "provisa-client/dist/provisa_client-*.whl",
        "provisa-client-sbom.cdx.json",
        "provisa-client-cve-report.json",
    ),
    ("release-packages.yml", "build-provisa-notebook"): (
        "provisa-notebook/dist/provisa_notebook-*.whl",
    ),
    ("release-packages.yml", "build-sdk-python"): (
        "provisa-sdk/python/dist/provisa_sdk-*.whl",
        "provisa-sdk/python/dist/provisa_sdk-*.tar.gz",
    ),
    ("release-packages.yml", "build-provisa-pyspark"): (
        "provisa-pyspark/dist/provisa_pyspark-*.whl",
        "provisa-pyspark/dist/provisa_pyspark-*.tar.gz",
    ),
    ("release-packages.yml", "build-sdk-typescript"): (
        "provisa-sdk/typescript/dist/provisa-sdk-*.tgz",
    ),
    ("release-packages.yml", "build-agent-react"): (
        "provisa-ui/packages/agent-react/pack/provisa-agent-react-*.tgz",
    ),
    ("release-packages.yml", "build-vscode-extension"): ("provisa-vscode/provisa-*.vsix",),
    ("release-packages.yml", "provisa-sbom"): ("provisa-sbom.cdx.json", "provisa-cve-report.json"),
}
#: Artifacts a release also keeps in the run, because a job of the same run reads them: the PyPI
#: uploads read every Python package's dist, and the install test, which runs on a release too
#: (REQ-1989, amended 2026-12-08), loads Zaychik from the amd64 core images.
_READ_IN_THE_RUN = {
    "python-client-dist",
    "provisa-notebook-dist",
    "sdk-python-dist",
    "provisa-pyspark-dist",
    "provisa-wheel-${{ matrix.label }}-dist",
    "core-images-amd64-tarball",
}


def _attach_steps(name: str, job: str) -> list[dict]:
    return [s for s in _load(name)["jobs"][job]["steps"] if s.get("uses") == _ATTACH]


def test_each_job_that_builds_a_release_asset_attaches_it_to_the_draft_itself():
    """Uploaded once, by the job that built it: alpha.510's publish leg downloaded every artifact
    (multi-GB image tarballs) and uploaded it again, 30+ minutes; GitHub has no server-side copy
    from an artifact to a release asset."""
    for (name, job), wanted in _ASSETS.items():
        body = _load(name)["jobs"][job]
        [step] = _attach_steps(name, job)
        where = f"{name}:{job}"
        # Only a release attaches: a dry run attaches nothing.
        assert step["if"] == "inputs.publish", where
        assert step["with"]["tag"] == "${{ inputs.version }}", where
        for asset in wanted:
            assert asset in step["with"]["files"], (where, asset)
        # The token may write the release, and the local action and the tag's notes page are on
        # disk: the job's first step is its checkout.
        assert body["permissions"]["contents"] == "write", where
        assert body["steps"][0]["uses"] == "actions/checkout@v4", where
    # No other job attaches anything.
    for name in {n for n, _j in _ASSETS} | set(_LEGS.values()):
        for job, body in _load(name)["jobs"].items():
            if "uses" in body:
                continue  # a called workflow; its own jobs are checked where it is tested
            if (name, job) not in _ASSETS:
                assert not _attach_steps(name, job), f"{name}:{job}"


def test_the_orchestrator_lets_each_leg_that_attaches_write_the_release():
    """A nested job cannot exceed its caller, and the repository's default token only reads."""
    orchestrator = _load("build-dmg.yml")["jobs"]
    for leg in {n for n, _j in _ASSETS}:
        caller = next(j for j, b in orchestrator.items() if b.get("uses", "").endswith(leg))
        assert orchestrator[caller]["permissions"]["contents"] == "write", caller


def test_a_dry_run_attaches_nothing_and_keeps_each_built_asset_in_the_run():
    """A dry run (the release's packaging check) leaves the run nothing, and its artifacts are
    where its installers are taken from: each asset is uploaded to the run on a dry run, and the
    upload fails when the file is missing -- the proof the asset set is whole. On a release the
    artifact is skipped unless another job of the run reads it."""
    for (name, job), _wanted in _ASSETS.items():
        if job == "provisa-sbom":
            continue  # reports, attached only; the dry run's scan already gates the job
        steps = _load(name)["jobs"][job]["steps"]
        uploads = [s for s in steps if s.get("uses") == "actions/upload-artifact@v4"]
        kept = [s for s in uploads if s["with"]["name"] in _READ_IN_THE_RUN]
        # The reports' own artifacts: test_a_release_of_a_dry_run_attaches_what_its_legs_would_have.
        dry = [
            s
            for s in uploads
            if s.get("if") == "${{ !inputs.publish }}" and not s["with"]["name"].endswith("-sbom")
        ]
        where = f"{name}:{job}"
        assert len(kept) + len(dry) == 1, (where, [s["with"]["name"] for s in uploads])
        for step in kept:
            assert "if" not in step, where
        for step in dry:
            assert step["with"]["if-no-files-found"] == "error", where


def test_a_release_of_a_dry_run_attaches_what_its_legs_would_have():
    """A release publishes its dry run's packages, and a dry run attaches and signs nothing: the
    SBOMs, the CVE reports and the source distributions go on the draft, and the JDBC driver is
    signed, from the files that run kept, before the undraft."""
    jobs = _load("build-dmg.yml")["jobs"]
    job = jobs[_ATTACH_RECORDS]
    assert set(job["needs"]) == {"full-set", _SOURCE, _ATTACH_FROM_RUN}
    for need in job["needs"]:
        assert f"needs.{need}.result == 'success'" in job["if"], need
    # A run on the tag attached them itself, and keeps no report artifact.
    assert f"needs.{_SOURCE}.outputs.packages_dry_run == 'true'" in job["if"]
    assert _ATTACH_RECORDS in jobs["publish"]["needs"]
    [download] = [s for s in job["steps"] if s.get("uses") == "actions/download-artifact@v4"]
    assert download["with"]["run-id"] == f"${{{{ needs.{_SOURCE}.outputs.packages }}}}"
    downloaded = set(download["with"]["pattern"].strip("{}").split(","))
    [attest] = [s for s in job["steps"] if "attest-build-provenance" in s.get("uses", "")]
    assert attest["with"]["subject-path"] == "records/jdbc-jar/*.jar"
    [attach] = [s for s in job["steps"] if s.get("uses") == _ATTACH]
    files = attach["with"]["files"].split()
    assert {f.split("/")[1] for f in files} | {"jdbc-jar"} == downloaded
    attached = {f.split("/")[2] for f in files}
    packages = _load("release-packages.yml")["jobs"]
    # Everything a leg attaches on a release that release-attach-from-run.yml does not.
    for name in ("build-python-client", "provisa-sbom", "build-jdbc", "build-sdk-python"):
        [step] = _attach_steps("release-packages.yml", name)
        for path in step["with"]["files"].split():
            if path.endswith((".json", ".tar.gz")):
                assert path.rsplit("/", 1)[1] in attached, path
    kept = {
        s["with"]["name"]: s
        for body in packages.values()
        for s in body.get("steps") or []
        if s.get("uses") == "actions/upload-artifact@v4"
    }
    assert downloaded <= set(kept)
    for name in downloaded:
        if name.endswith("-sbom"):
            assert kept[name]["if"] == "${{ !inputs.publish }}"
            assert kept[name]["with"]["path"] == "sbom/"
            assert kept[name]["with"]["if-no-files-found"] == "error"


def test_the_attach_action_drafts_and_uploads_and_never_undrafts():
    text = (_ROOT / ".github" / "actions" / "attach-release-assets" / "action.yml").read_text()
    action = yaml.safe_load(text)
    assert set(action["inputs"]) == {"tag", "files"}, "a switch belongs to the caller's if"
    steps = action["runs"]["steps"]
    assert steps[0]["uses"] == "./.github/actions/ensure-release"
    assert steps[0]["with"] == {"tag": "${{ inputs.tag }}"}
    run = steps[1]["run"]
    assert 'gh release upload "$TAG" "${upload[@]}" --clobber' in run
    # GitHub refuses an asset of 2 GiB or more: the action checks every file before uploading any.
    assert run.index('bash "$CHECK" "${upload[@]}"') < run.index("gh release upload")
    assert steps[1]["env"]["CHECK"] == (
        "${{ github.action_path }}/../check-release-asset-size/check.sh"
    )
    assert '[ "$missing" = 0 ]' in run
    assert "gh release edit" not in text and "--draft=false" not in text
    assert "if" not in steps[0] and "if" not in steps[1]


def test_the_publish_leg_copies_no_asset_and_verifies_every_one():
    """The publish leg downloads nothing and attaches nothing: it reads the draft's asset list,
    refuses to undraft when any expected asset is missing, and undrafts."""
    text = (_WORKFLOWS / "release-publish.yml").read_text()
    assert "download-artifact" not in text
    assert "softprops/action-gh-release" not in text and "gh release upload" not in text
    assert _ATTACH not in text
    steps = _publish_job()["steps"]
    [verify] = [s for s in steps if s["name"].startswith("Publish release")]
    assert verify["if"] == "inputs.publish"
    required = verify["env"]["REQUIRED"]
    names = {
        a.removeprefix("outputs.")
        for wanted in _ASSETS.values()
        for a in wanted
        if a.startswith("outputs.")
    }
    for output in names:
        assert f"${{{{ needs.metadata.outputs.{output} }}}}" in required, output
    py = "${{ needs.metadata.outputs.py_version }}"
    for wheel in (
        f"provisa_client-{py}-py3-none-any.whl",
        f"provisa_notebook-{py}-py3-none-any.whl",
        f"provisa_sdk-{py}-py3-none-any.whl",
        "provisa-sdk-${{ needs.metadata.outputs.npm_version }}.tgz",
        "provisa-${{ needs.metadata.outputs.npm_version }}.vsix",
        f"provisa-{py}-cp312-cp312-manylinux_2_28_x86_64.whl",
        f"provisa-{py}-cp312-cp312-manylinux_2_28_aarch64.whl",
        f"provisa-{py}-cp312-cp312-macosx_*_arm64.whl",
        f"provisa-{py}-cp312-cp312-win_amd64.whl",
    ):
        assert wheel in required.splitlines(), wheel
    assert "gh release view" in verify["run"] and "exit 1" in verify["run"]


def test_no_installer_carries_the_duckdb_extensions_as_a_release_asset():
    """REQ-294 (amended 2026-11-22): every install stages the extensions at first launch from the
    release's Pages index; no installer carries them as a separate release asset. The
    provisa-duckdb-ext wheels stay required release assets: the Pages index links to them."""
    metadata = (_ROOT / ".github/actions/release-metadata/action.yml").read_text()
    assert "duckdb_extensions_name" not in metadata
    assert "provisa-duckdb-extensions-" not in metadata

    macos = _load("release-macos.yml")["jobs"]
    assert "duckdb_extensions_name" not in macos["metadata"]["outputs"]
    core = macos["build-macos-core"]["steps"]
    build = next(s for s in core if "build-dmg.sh stage" in s.get("run", ""))
    assert "DUCKDB_EXTENSIONS_ASSET" not in build["env"]
    assert not [s for s in core if s.get("uses") == _ATTACH]
    assert not [
        s
        for s in core
        if s.get("uses", "").startswith("actions/upload-artifact") and "duckdb" in s["with"]["name"]
    ]

    assert (
        "duckdb_extensions_name" not in _load("release-publish.yml")["jobs"]["metadata"]["outputs"]
    )
    verify = next(
        s for s in _publish_job()["steps"] if s.get("name", "").startswith("Publish release")
    )
    required = verify["env"]["REQUIRED"]
    assert "duckdb_extensions_name" not in required
    assert "provisa_duckdb_ext-*-py3-none-macosx_*_arm64.whl" in required.splitlines()


def test_a_cve_scan_gives_the_advisory_lookup_time_to_answer():
    """pip-audit's lookup of PyPI has a 15 s socket timeout by default; on v0.1.0-alpha.478 it
    timed out and failed the server wheel's job with no finding at all (run 37959190134). Every
    scan gives it 60 s. A timeout still fails the job -- a scan that did not finish is not a
    pass -- and pip-audit has no retry option of its own, so none is wrapped around it."""
    scans = []
    for path in sorted((_ROOT / ".github" / "workflows").glob("*.yml")):
        for line in path.read_text().splitlines():
            code = line.split("#")[0]
            if "pip-audit -" in code and "pip install" not in code:
                scans.append((path.name, code.strip()))
    assert len(scans) == 5, scans
    for name, command in scans:
        assert "pip-audit --timeout 60 " in command, f"{name}: {command}"
        assert "||" not in command and "until " not in command and "retry" not in command, name


def test_no_publication_is_reachable_without_every_build():
    """Nothing that cannot be taken back happens until every artifact exists. Every job that
    uploads to PyPI, pushes an image or attaches to and undrafts the release is a job of the
    publish leg, which the orchestrator starts only after every other leg -- so each needs every
    job that builds or packages an artifact. On v0.1.0-alpha.478 the release was undrafted and
    the client was on PyPI while the server wheel's job had failed (run 37959190134)."""
    where: dict[str, str] = {}
    builds: dict[str, str] = {}
    for leg, name in {**_LEGS, "orchestrator": "build-dmg.yml"}.items():
        for job, body in _load(name)["jobs"].items():
            # A job that calls a leg is not the build.
            if job.startswith(("build-", "package-")) and "uses" not in body:
                builds[job] = leg
            for step in body.get("steps") or []:
                if _publishes(step):
                    where[job] = leg
    assert where == {
        "publish-pypi": "orchestrator",
        "publish-python-runtime-pypi": "orchestrator",
        "publish-spacy-model-pypi": "orchestrator",
        "publish-provisa-pypi": "orchestrator",
        **{push: "orchestrator" for push in _IMAGE_PUSHES},
        "publish-release": "publish",
        "publish-engine-image": "publish",
        "publish-zaychik-image": "publish",
    }
    assert len(builds) >= 15 and "publish" not in builds.values(), builds
    orchestrator = _load("build-dmg.yml")["jobs"]
    legs_built = set(builds.values())
    assert legs_built == set(_LEGS) - {"publish"}
    # Every PyPI publication needs every build (provisa's also its pinned notebook package) and,
    # REQ-1989 (amended 2026-12-08), the install test and the full set; the publish leg needs them
    # too, so the release is undrafted only after every wheel is on PyPI.
    for job in _PYPI:
        assert set(orchestrator[job]["needs"]) == (
            legs_built | _PUBLISH_GATES | {_SOURCE, _ATTACH_FROM_RUN} | _PYPI_AFTER.get(job, set())
        ), job
    for job in _IMAGE_PUSHES:
        assert set(orchestrator[job]["needs"]) == legs_built | {
            "full-set",
            _SOURCE,
            _ATTACH_FROM_RUN,
        }, job
    assert set(orchestrator["publish"]["needs"]) == (
        legs_built
        | _PUBLISH_GATES
        | set(_PYPI)
        | set(_IMAGE_PUSHES)
        | {_SOURCE, _ATTACH_EXTENSIONS, _ATTACH_FROM_RUN, _ATTACH_RECORDS}
    )
    # The image push is gated as the PyPI uploads are: never on a dry run.
    for push in _IMAGE_PUSHES:
        gate = orchestrator["publish"]["with"]["publish"]
        assert orchestrator[push]["if"].startswith(gate.removesuffix(" }}") + " && "), push
    # A dry run skips the two publications; the publish leg (the asset check) still runs, and
    # never after one that failed.
    ran = orchestrator["publish"]["if"]
    assert "!cancelled()" in ran and "contains(needs.*.result, 'failure')" in ran
    # Inside the leg the release only after the engine and zaychik images of its version (518 was
    # published without its engine image); and the release job runs on a dry run, never after a
    # failed need.
    leg = _load("release-publish.yml")["jobs"]
    assert {"publish-engine-image", "publish-zaychik-image"} <= set(leg["publish-release"]["needs"])
    ran = leg["publish-release"]["if"]
    assert "!cancelled()" in ran and "contains(needs.*.result, 'failure')" in ran


def _uploaded(job: dict) -> set[str]:
    """The artifact names a job uploads: its own steps', those of the local composite actions it
    runs (their `${{ inputs.* }}` filled from the step's `with` or the input's default), and every
    job's of a reusable workflow it calls."""
    if "uses" in job:
        called = yaml.safe_load((_ROOT / job["uses"].removeprefix("./")).read_text())
        return {name for body in called["jobs"].values() for name in _uploaded(body)}
    names: set[str] = set()
    for step in job.get("steps") or []:
        uses = str(step.get("uses", ""))
        if uses == "actions/upload-artifact@v4":
            names.add(step["with"]["name"])
        elif uses.startswith("./.github/actions/"):
            action = yaml.safe_load((_ROOT / uses.removeprefix("./") / "action.yml").read_text())
            given = {
                key: str(spec.get("default", ""))
                for key, spec in (action.get("inputs") or {}).items()
            } | {key: str(value) for key, value in (step.get("with") or {}).items()}
            for inner in action["runs"].get("steps") or []:
                if inner.get("uses") == "actions/upload-artifact@v4":
                    name = inner["with"]["name"]
                    for key, value in given.items():
                        name = name.replace("${{ inputs.%s }}" % key, value)
                    names.add(name)
    return names


def _release_jobs() -> dict[tuple[str, str], set[tuple[str, str]]]:
    """Every job of the release (the orchestrator's and each leg's), keyed (leg, job), with the
    jobs that finish before it starts: its own leg's `needs`, and every job of each leg its leg
    needs, transitively."""
    orchestrator = _load("build-dmg.yml")["jobs"]

    def listed(body: dict) -> list[str]:
        needs = body.get("needs") or []
        return [needs] if isinstance(needs, str) else list(needs)

    called = {
        leg: name
        for leg, name in {**_LEGS, **_INSTALL_TEST, **_ATTACH_WORKFLOW}.items()
        if leg in orchestrator
    }
    jobs = {leg: _load(name)["jobs"] for leg, name in called.items()}
    jobs["orchestrator"] = {j: b for j, b in orchestrator.items() if "uses" not in b}
    before: dict[tuple[str, str], set[tuple[str, str]]] = {}

    def nodes_of(need: str) -> list[tuple[str, str]]:
        """What an orchestrator-level need names: every job of a leg, or one orchestrator job."""
        if need in called:
            return [(need, job) for job in jobs[need]]
        return [("orchestrator", need)]

    def preceding(node: tuple[str, str]) -> set[tuple[str, str]]:
        if node in before:
            return before[node]
        leg, job = node
        if leg == "orchestrator":
            direct = [n for need in listed(jobs[leg][job]) for n in nodes_of(need)]
        else:
            direct = [(leg, need) for need in listed(jobs[leg][job])]
            direct += [n for need in listed(orchestrator[leg]) for n in nodes_of(need)]
        found: set[tuple[str, str]] = set()
        for need in direct:
            found |= {need} | preceding(need)
        before[node] = found
        return found

    for leg, body in jobs.items():
        for job in body:
            preceding((leg, job))
    return before


def test_every_artifact_a_release_job_takes_is_built_before_it():
    """A job takes an artifact of the run only from a job that has finished: one it needs, in its
    own leg or in a leg its leg needs. Run 48210249720: the release's first leg then needed provisa-python-runtime, which the prebuilt leg (after it) built and this same
    release published to PyPI only after every leg; the block asked PyPI and found nothing."""
    before = _release_jobs()
    loaded = {"orchestrator": _load("build-dmg.yml")["jobs"]} | {
        leg: _load(name)["jobs"]
        for leg, name in {**_LEGS, **_INSTALL_TEST, **_ATTACH_WORKFLOW}.items()
    }
    uploads: dict[str, set[tuple[str, str]]] = {}
    for leg, job in before:
        for name in _uploaded(loaded[leg][job]):
            uploads.setdefault(name, set()).add((leg, job))
    taken = 0
    for (leg, job), earlier in before.items():
        for step in loaded[leg][job].get("steps") or []:
            if step.get("uses") != "actions/download-artifact@v4":
                continue
            name = (step.get("with") or {}).get("name")
            if name is None or "${{" in name:
                continue  # a pattern or a computed name: its own leg's test names its builder
            taken += 1
            assert uploads.get(name, set()) & earlier, (
                f"{leg}:{job} takes {name} before it is built"
            )
    assert taken >= 10, taken
    # The Windows installer's CPython: built in its own leg, before the installer.
    assert ("python-runtime", "package-python-runtime") in before[("windows", "build-windows-core")]


@pytest.mark.parametrize(
    ("step", "publishes"),
    [
        # A connector's build as J1166 landed it: built and pushed in the first leg.
        (
            {
                "run": "uv run provisa connector build https://github.com/x/y.git --name spark "
                "--image ghcr.io/x/spark --arch amd64 --registry-user bot "
                "--registry-password-env REGISTRY_PASSWORD > block.yaml"
            },
            True,
        ),
        # A build with no sign-in still pushes (anonymously) unless it writes a layout.
        ({"run": "provisa connector build g --name s --image r/s --arch amd64"}, True),
        ({"run": "provisa connector rebuild --config model.yaml --write"}, True),
        ({"run": "provisa connector push image --config c.yaml --name spark"}, True),
        ({"run": "docker push ghcr.io/x/y:1"}, True),
        ({"run": "oras push ghcr.io/x/y:1 a.tar"}, True),
        ({"run": "skopeo copy oci:image docker://ghcr.io/x/y:1"}, True),
        ({"run": "crane push image.tar ghcr.io/x/y:1"}, True),
        ({"uses": "docker/login-action@v3"}, True),
        ({"uses": "docker/build-push-action@v6", "with": {"push": False}}, True),
        # Built into the run, nothing pushed.
        (
            {
                "run": "uv run provisa connector build g --name spark --image ghcr.io/x/spark "
                "--arch amd64 --oci-layout spark-connector-image > block.yaml"
            },
            False,
        ),
        ({"uses": "actions/upload-artifact@v4"}, False),
        ({"run": "docker build --platform linux/amd64 --output type=local,dest=w ."}, False),
    ],
)
def test_an_image_push_is_seen_as_a_publication(step, publishes):
    """REQ-2225: a step that pushes an image leaves the run as surely as a PyPI upload, so it is
    held to the same rule -- J1166's connector build pushed from the first leg and was not seen."""
    assert _publishes(step) is publishes


def test_pypi_is_published_from_the_orchestrator_never_a_reusable_workflow():
    """PyPI trusted publishing does not accept a token whose job_workflow_ref is a reusable
    workflow: alpha.483's PyPI jobs, then in release-publish.yml, failed with invalid-publisher
    (run 38588660256). Every PyPI upload is a job of a top-level workflow, gated as its other
    publications are and holding the OIDC token alone; nothing uploads with twine."""
    uploaders = set()
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text())
        reusable = "workflow_call" in (workflow.get(True) or {})
        for job, body in (workflow.get("jobs") or {}).items():
            steps = body.get("steps") or []
            assert not any("twine upload" in str(s.get("run", "")) for s in steps), path.name
            if any("pypi-publish" in str(step.get("uses", "")) for step in steps):
                assert not reusable, f"{path.name}:{job} publishes to PyPI from a reusable workflow"
                # The OIDC token, and the checkout of the digest check (REQ-1989); the release's
                # also a read of the earlier run whose builds it publishes (publish_from_run).
                held = {"contents": "read", "id-token": "write"}
                # Each downloads the files of the run it publishes, another run's on a release
                # publishing its dry run (REQ-1989).
                if path.name in ("build-dmg.yml", "build-pg-extensions.yml"):
                    held["actions"] = "read"
                assert body["permissions"] == held, f"{path.name}:{job}"
                uploads = [s for s in steps if "pypi-publish" in str(s.get("uses", ""))]
                for step in uploads:
                    assert step["uses"] == "pypa/gh-action-pypi-publish@release/v1"
                    assert step["with"]["attestations"] is True, f"{path.name}:{job}"
                uploaders.add((path.name, job))
    assert uploaders == {
        ("build-dmg.yml", "publish-pypi"),
        ("build-dmg.yml", "publish-python-runtime-pypi"),
        ("build-dmg.yml", "publish-spacy-model-pypi"),
        ("build-dmg.yml", "publish-provisa-pypi"),
        ("build-pg-extensions.yml", "publish-pypi"),
    }
    orchestrator = _load("build-dmg.yml")["jobs"]
    gate = orchestrator["publish"]["with"]["publish"]
    for job in _PYPI:
        assert orchestrator[job]["if"].startswith(gate.removesuffix(" }}") + " && "), job
        # One pending trusted publisher per repo+workflow+environment: env `pypi` satisfies
        # provisa-sdk's (any env) and provisa-pyspark's (env pypi).
        assert orchestrator[job]["environment"] == _PYPI_ENV.get(job, "pypi"), job


def test_every_python_package_of_the_release_is_uploaded_to_pypi():
    """Maintainer 2026-12-01: `pip install provisa` pulls only from PyPI, so every Python package
    the release builds goes there: the orchestrator's PyPI jobs download each package's dist from
    the run (the release keeps it there), and provisa-pg-ext goes from the workflow that builds it."""
    orchestrator = _load("build-dmg.yml")["jobs"]

    def downloaded(job: str) -> str:
        """The artifacts a PyPI job uploads: those it downloads, less their recorded digests."""
        [step] = [
            s for s in orchestrator[job]["steps"] if s.get("uses") == "actions/download-artifact@v4"
        ]
        if "name" in step["with"]:
            return step["with"]["name"]
        return ",".join(_artifacts_of(step["with"]["pattern"]))

    deps = downloaded("publish-pypi")
    for artifact in (
        "python-client-dist",
        "provisa-notebook-dist",
        "sdk-python-dist",
        "provisa-pyspark-dist",
        "provisa-duckdb-ext-wheels",
    ):
        assert artifact in deps, artifact
    # Maintainer 2026-12-01: the pinned python-build-standalone, republished on PyPI from its own job.
    assert "provisa-python-runtime-wheels" not in deps
    assert downloaded("publish-python-runtime-pypi") == "provisa-python-runtime-wheels"
    # The spaCy model's pending publisher is registered with environment pypi-spacy-model.
    assert "provisa-spacy-model-dist" not in deps
    # This run's: the packages leg's build, or publish-source's rebuild (publish_from_run).
    assert downloaded("publish-spacy-model-pypi") == (
        "provisa-spacy-model-dist,provisa-spacy-model-rebuilt-dist"
    )
    assert downloaded("publish-provisa-pypi") == "provisa-wheel-*-dist"
    pg = _load("build-pg-extensions.yml")["jobs"]["publish-pypi"]
    assert pg["if"].startswith("${{ inputs.publish && ")
    assert set(pg["needs"]) == {"wheel", "verify-published", "full-set"}
    [step] = [s for s in pg["steps"] if s.get("uses") == "actions/download-artifact@v4"]
    assert _artifacts_of(step["with"]["pattern"]) == ["provisa-pg-ext-wheels"]


def test_the_publish_leg_requires_the_client_and_notebook_wheels_as_release_assets():
    """The client, notebook and SDK wheels are also release assets the undraft verifies, beside
    their PyPI uploads."""
    step = next(s for s in _publish_job()["steps"] if "Publish release" in s.get("name", ""))
    required = step["env"]["REQUIRED"]
    assert "provisa_client-" in required and "provisa_notebook-" in required
    assert "provisa_sdk-" in required


def test_the_extension_wheels_are_attached_and_published_to_pypi():
    """provisa-duckdb-ext and provisa-pg-ext are release assets and PyPI packages: each workflow
    attaches its wheels under the publish input from a job holding no id-token. provisa-pg-ext goes
    to PyPI from its own workflow; provisa-duckdb-ext's workflow is also a reusable one (the release
    calls it), so the orchestrator uploads the wheels the release's own run built.

    REQ-898 (amended 2026-12-07): provisa-pg-ext ships one wheel per platform per PostgreSQL major,
    provisa-pg-ext for 16 and provisa-pg-ext-pg<major> for each other major. The draft gets, and
    PyPI is sent, exactly those distributions and nothing else from dist-pg-ext."""
    for name, wheels in (
        ("build-duckdb-extensions.yml", {"dist-ext/provisa_duckdb_ext-*.whl"}),
        ("build-pg-extensions.yml", set(_PG_EXT_WHEELS)),
    ):
        workflow = _load(name)
        assert workflow[True]["workflow_dispatch"]["inputs"]["publish"]["default"] is False
        job = workflow["jobs"]["wheel"]
        assert "id-token" not in job["permissions"]
        attach = [s for s in job["steps"] if s.get("uses") == _ATTACH]
        assert len(attach) == 1 and attach[0]["if"] == "inputs.publish", name
        attached = {f for f in attach[0]["with"]["files"].split() if f.endswith(".whl")}
        assert attached == wheels, (name, attached)
    duckdb = (_ROOT / ".github" / "workflows" / "build-duckdb-extensions.yml").read_text()
    for line in duckdb.splitlines():
        if not line.lstrip().startswith("#"):
            assert "pypi-publish" not in line, line
    assert "workflow_call" in _load("build-duckdb-extensions.yml")[True]
    assert "provisa-duckdb-ext-wheels" in str(_load("build-dmg.yml")["jobs"]["publish-pypi"])
    # REQ-1989: built once, in the dry run. The cut starts no DuckDB extension build on the tag,
    # and build-pg-extensions.yml there publishes its dry run's wheels, building nothing
    # (test_release_extensions_from_dry_run.py).
    cut = (_WORKFLOWS / "release-cut.yml").read_text()
    assert "build-duckdb-extensions.yml" not in cut
    assert (
        'gh workflow run build-pg-extensions.yml --ref "$VERSION" -f publish=true'
        ' -f publish_from_run="$PG_EXT_RUN"'
    ) in cut
    step = next(s for s in _publish_job()["steps"] if "Publish release" in s.get("name", ""))
    required = step["env"]["REQUIRED"]
    assert required.count("provisa_duckdb_ext-") == 4

    pg_ext = _load("build-pg-extensions.yml")["jobs"]
    uploaded = [
        s["with"]["name"]
        for s in pg_ext["wheel"]["steps"]
        if "upload-artifact" in str(s.get("uses"))
    ]
    downloaded = [
        name
        for s in pg_ext["publish-pypi"]["steps"]
        if "download-artifact" in str(s.get("uses"))
        for name in _artifacts_of(s["with"]["pattern"])
    ]
    assert downloaded and downloaded[0] in uploaded, (downloaded, uploaded)
    [upload] = [
        s
        for s in pg_ext["wheel"]["steps"]
        if "upload-artifact" in str(s.get("uses")) and s["with"]["name"] == downloaded[0]
    ]
    assert set(upload["with"]["path"].split()) == set(_PG_EXT_WHEELS)
    assert upload["with"]["if-no-files-found"] == "error"


def test_the_pg_ext_wheel_globs_name_each_major_distribution_and_nothing_else():
    """provisa_pg_ext-*.whl takes only the PostgreSQL 16 project, provisa_pg_ext_pg*-*.whl only
    the per-major projects; any other wheel in dist-pg-ext matches neither (REQ-898)."""

    def matched(wheel: str) -> list[str]:
        return [g for g in _PG_EXT_WHEELS if fnmatch.fnmatchcase(f"dist-pg-ext/{wheel}", g)]

    assert matched("provisa_pg_ext-0.3.0-py3-none-manylinux_2_35_x86_64.whl") == [
        "dist-pg-ext/provisa_pg_ext-*.whl"
    ]
    assert matched("provisa_pg_ext_pg17-0.3.0-py3-none-macosx_15_0_arm64.whl") == [
        "dist-pg-ext/provisa_pg_ext_pg*-*.whl"
    ]
    assert matched("provisa_pg_ext_pg18-0.3.0-py3-none-win_amd64.whl") == [
        "dist-pg-ext/provisa_pg_ext_pg*-*.whl"
    ]
    for other in ("provisa_duckdb_ext-0.3.0-py3-none-any.whl", "wheel-0.45.1-py3-none-any.whl"):
        assert matched(other) == [], other


#: The provisa-pg-ext wheels the undraft requires (REQ-898, amended 2026-12-07): one per
#: PostgreSQL major per Unix platform the wheel job always builds. Windows is its own optional build.
_PG_EXT_REQUIRED = {
    f"{dist}-*-py3-none-{tag}.whl"
    for dist in ("provisa_pg_ext", "provisa_pg_ext_pg17")
    for tag in (
        "macosx_15_0_arm64",
        "manylinux_2_35_x86_64",
        "manylinux_2_35_aarch64",
    )
}


def _pg_ext_collect():
    spec = importlib.util.spec_from_file_location(
        "pg_ext_collect_release", _ROOT / "packaging" / "pg-ext" / "collect.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_undraft_requires_the_pg_ext_wheel_of_every_mandatory_platform_and_major():
    """The publish leg refuses to undraft without a provisa-pg-ext wheel for each platform and
    PostgreSQL major the unix job builds: the wheel job runs only when every unix bundle built, so
    each of those wheels is always attached. The Windows wheel is not required: a red Windows build
    leaves the Unix wheels to publish (REQ-898, amended 2026-12-07)."""
    collect = _pg_ext_collect()
    pg_ext = _load("build-pg-extensions.yml")["jobs"]
    assert "needs.unix.result == 'success'" in pg_ext["wheel"]["if"]
    assert "windows" not in pg_ext["wheel"]["if"]

    def wheel_name(platform: str, major: str) -> str:
        dist = collect.project_name(major).replace("-", "_")
        return f"{dist}-0.3.0-py3-none-{collect.PLATFORMS[platform]}.whl"

    mandatory = {
        wheel_name(f"{t['os']}-{t['arch']}", t["pg"].split(".")[0])
        for t in pg_ext["unix"]["strategy"]["matrix"]["include"]
    }
    assert len(mandatory) == 6, mandatory

    step = next(s for s in _publish_job()["steps"] if "Publish release" in s.get("name", ""))
    required = {
        line.strip()
        for line in step["env"]["REQUIRED"].splitlines()
        if line.strip().startswith("provisa_pg_ext")
    }
    assert required == _PG_EXT_REQUIRED

    for wheel in mandatory:
        hits = [r for r in required if fnmatch.fnmatchcase(wheel, r)]
        assert len(hits) == 1, (wheel, hits)
        assert any(fnmatch.fnmatchcase(f"dist-pg-ext/{wheel}", g) for g in _PG_EXT_WHEELS), wheel
    for pattern in required:
        assert any(fnmatch.fnmatchcase(w, pattern) for w in mandatory), pattern
    windows = wheel_name("windows-x64", collect.PRIMARY_MAJOR)
    assert not any(fnmatch.fnmatchcase(windows, r) for r in required), windows


# ── Publish only what passed (REQ-1989, amended 2026-12-08) ─────────────────────────────────

#: The install-test job each publishing workflow's uploads need green, beside its full-set job.
#: A workflow that gains a PyPI or Maven Central upload is named here, or this test fails.
_INSTALL_TEST_OF = {"build-dmg.yml": "install-host", "build-pg-extensions.yml": "verify-published"}
#: A Maven Central upload: the Portal's publisher API, or a Maven deploy.
_MAVEN_CENTRAL = re.compile(
    r"central\.sonatype\.com|publisher/upload|oss\.sonatype\.org|\bmvn\b[^\n]*\bdeploy\b"
)
_COLLECT = "python3 scripts/ci/stage_local_registries.py collect --staged staged --out dist"
_PINNED = 'python3 packaging/python-runtime/build_wheels.py index dist "$RUNNER_TEMP/pinned-index"'
#: The workflows that build the artifacts the uploads take, each beside its recorded digests.
_BUILDERS = (
    "build-dmg.yml",
    "release-packages.yml",
    "build-duckdb-extensions.yml",
    "build-pg-extensions.yml",
    "release-python-runtime.yml",
)


def _artifacts_of(pattern: str) -> list[str]:
    """The artifacts a download pattern names, less their ``-sha256`` lists; each listed must
    come with its list."""
    names = pattern.strip("{}").split(",")
    lists = {n for n in names if n.endswith("-sha256")}
    artifacts = [n for n in names if n not in lists]
    assert {f"{n}-sha256" for n in artifacts} == lists, pattern
    return artifacts


def _central_uploads(step: dict) -> bool:
    return bool(_MAVEN_CENTRAL.search(f"{step.get('uses') or ''}\n{step.get('run') or ''}"))


def _publishing_jobs() -> list[tuple[str, str, dict]]:
    """Every job of every workflow that uploads to PyPI or Maven Central."""
    found = []
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        for job, body in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            steps = body.get("steps") or []
            if any("pypi-publish" in str(s.get("uses", "")) or _central_uploads(s) for s in steps):
                found.append((path.name, job, body))
    return found


def test_no_publish_job_lacks_the_full_set_and_install_test_gate():
    """PyPI and Maven Central versions cannot be replaced, so every job that uploads to either
    needs its workflow's full-set and install-test jobs, and runs only when both succeeded."""
    jobs = _publishing_jobs()
    assert {(name, job) for name, job, _ in jobs} == {
        ("build-dmg.yml", "publish-pypi"),
        ("build-dmg.yml", "publish-python-runtime-pypi"),
        ("build-dmg.yml", "publish-spacy-model-pypi"),
        ("build-dmg.yml", "publish-provisa-pypi"),
        ("build-pg-extensions.yml", "publish-pypi"),
    }
    for name, job, body in jobs:
        assert name in _INSTALL_TEST_OF, f"{name}:{job} uploads with no install test named"
        gates = {"full-set", _INSTALL_TEST_OF[name]}
        needs = body["needs"]
        assert gates <= set([needs] if isinstance(needs, str) else needs), (name, job)
        for gate in sorted(gates):
            assert f"needs.{gate}.result == 'success'" in body["if"], (name, job, gate)
        assert "publish" in body["if"], (name, job)


def test_each_full_set_gate_is_the_cuts_gate_lenient_for_an_alpha():
    """The full-set job of each publishing workflow is the cut's own gate on the tag's commit,
    without --strict (maintainer 2026-12-10): an alpha passes with its runs not green listed, any
    other version needs every run green (test_the_full_set_gate_is_lenient_only_for_an_alpha)."""
    for name in _INSTALL_TEST_OF:
        job = _load(name)["jobs"]["full-set"]
        assert "publish" in job["if"], name
        assert job["permissions"] == {"contents": "read", "actions": "read"}, name
        [checkout] = [s for s in job["steps"] if s.get("uses") == "actions/checkout@v4"]
        assert checkout["with"]["fetch-depth"] == 0, name
        [gate] = [s for s in job["steps"] if "release_gate.py" in str(s.get("run", ""))]
        command = " ".join(gate["run"].split())
        assert command == (
            'python3 scripts/release_gate.py --version "$VERSION" '
            '--branch "release/$VERSION" --sha "$GITHUB_SHA" --out "$RUNNER_TEMP/gate.md"'
        ), name
        assert gate["env"]["GH_TOKEN"] == "${{ github.token }}", name
        assert not any(_publishes(step) for step in job["steps"]), name


def test_no_publish_job_uploads_a_file_without_checking_its_recorded_digest():
    """Each upload's directory is filled only by the digest check: every artifact downloaded with
    its recorded SHA-256 list and checked against it (collect), or the python-runtime wheels
    checked against the sums their pins name, before the upload step and never merged unchecked."""
    for name, job, body in _publishing_jobs():
        steps = body["steps"]
        runs = [" ".join(str(s.get("run", "")).split()) for s in steps]
        [upload] = [i for i, s in enumerate(steps) if "pypi-publish" in str(s.get("uses", ""))]
        assert steps[upload]["with"]["packages-dir"] == "dist/", (name, job)
        checks = [i for i, r in enumerate(runs) if r in (_COLLECT, _PINNED)]
        assert len(checks) == 1 and checks[0] < upload, (name, job, runs)
        downloads = [s for s in steps if s.get("uses") == "actions/download-artifact@v4"]
        assert len(downloads) == 1, (name, job)
        given = downloads[0]["with"]
        assert "merge-multiple" not in given, (name, job)
        if runs[checks[0]] == _COLLECT:
            assert given["path"] == "staged/", (name, job)
            assert _artifacts_of(given["pattern"]), (name, job)
        else:
            assert given == {
                "name": "provisa-python-runtime-wheels",
                "path": "dist/",
                # This run's, or the earlier run's whose Python runtime the release publishes.
                "run-id": "${{ needs.publish-source.outputs.python_runtime || github.run_id }}",
                "github-token": (
                    "${{ needs.publish-source.outputs.python_runtime != '' && github.token || '' }}"
                ),
            }, job
        [checkout] = [s for s in steps if s.get("uses") == "actions/checkout@v4"]
        assert "sparse-checkout" in checkout["with"], (name, job)


def test_every_artifact_a_publish_job_takes_is_recorded_where_it_is_built():
    """Each artifact a publish job collects is uploaded by its build job beside its
    ``<artifact>-sha256`` list, recorded from the same directory the artifact holds."""
    built: dict[str, tuple[str, dict]] = {}
    for workflow in _BUILDERS:
        for job, body in _load(workflow)["jobs"].items():
            for step in body.get("steps") or []:
                if step.get("uses") == "actions/upload-artifact@v4":
                    built[step["with"]["name"]] = (f"{workflow}:{job}", body)
    collected = 0
    for name, job, body in _publishing_jobs():
        for step in body["steps"]:
            if step.get("uses") != "actions/download-artifact@v4" or "pattern" not in step["with"]:
                continue
            for artifact in _artifacts_of(step["with"]["pattern"]):
                matches = [
                    b
                    for b in built
                    if fnmatch.fnmatchcase(b.replace("${{ matrix.label }}", "x"), artifact)
                ]
                assert matches, f"{name}:{job} collects {artifact}, which nothing builds"
                for match in matches:
                    where, builder = built[match]
                    assert f"{match}-sha256" in built, f"{where} keeps {match} without its digests"
                    steps = builder["steps"]
                    [up] = [
                        s
                        for s in steps
                        if s.get("uses") == "actions/upload-artifact@v4"
                        and s["with"]["name"] == match
                    ]
                    [record] = [
                        s
                        for s in steps
                        if "stage_local_registries.py record" in str(s.get("run", ""))
                    ]
                    root = str(record["run"]).split("--root ", 1)[1].split()[0]
                    paths = str(up["with"]["path"]).split()
                    assert all(p.rstrip("/").startswith(root) for p in paths), (where, root, paths)
                    assert steps.index(record) < steps.index(up), where
                    collected += 1
    assert collected >= 7, collected


def test_the_install_tests_check_the_files_the_publish_jobs_upload():
    """What is installed is checked against the very lists the uploads are checked against: the
    release's install test takes the run's wheels beside their ``-sha256`` lists, and provisa-pg-ext's
    checks the wheels it downloads from the draft against the wheel job's list before installing."""
    install = _load("release-install-host.yml")["jobs"]["local-pip-index"]
    taken = {
        artifact
        for s in install["steps"]
        if s.get("uses") == "actions/download-artifact@v4"
        for artifact in _artifacts_of(s["with"]["pattern"])
    }
    uploaded = {
        artifact
        for _, job, body in _publishing_jobs()
        for s in body["steps"]
        if s.get("uses") == "actions/download-artifact@v4" and "pattern" in s["with"]
        for artifact in _artifacts_of(s["with"]["pattern"])
    }
    assert {"provisa-notebook-dist", "provisa-duckdb-ext-wheels"} <= taken & uploaded
    assert any(fnmatch.fnmatchcase(t, "provisa-wheel-*-dist") for t in taken)
    verify = _load("build-pg-extensions.yml")["jobs"]["verify-published"]
    steps = verify["steps"]
    downloads = [s for s in steps if s.get("uses") == "actions/download-artifact@v4"]
    [sums] = [s for s in downloads if "if" not in s]
    assert sums["with"]["name"] == "provisa-pg-ext-wheels-sha256"
    # A dry run attaches nothing: it proves the run's own wheel artifact, checked against the
    # same recorded SHA-256 (run 48704291557 found the verify failure only on publish). A release
    # publishing its dry run proves that run's (REQ-1989: built once).
    [dry] = [s for s in downloads if "if" in s]
    assert dry["if"] == "${{ !inputs.publish || inputs.publish_from_run != '' }}"
    assert dry["with"]["name"] == "provisa-pg-ext-wheels"
    assert verify["if"] == (
        "${{ !cancelled() && (needs.wheel.result == 'success'"
        " || needs.from-run.result == 'success') }}"
    )
    [install_step] = [s for s in steps if "gh release download" in str(s.get("run", ""))]
    lines = str(install_step["run"]).splitlines()
    fetched = next(i for i, line in enumerate(lines) if "gh release download" in line)
    checked = next(
        i for i, line in enumerate(lines) if "stage_local_registries.py check --sums" in line
    )
    installed = next(i for i, line in enumerate(lines) if "--find-links" in line)
    assert fetched < checked < installed


def _staging():
    spec = importlib.util.spec_from_file_location(
        "stage_local_registries_release", _ROOT / "scripts" / "ci" / "stage_local_registries.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stage(staging, root: Path, name: str, files: dict[str, bytes]) -> Path:
    artifact = root / name
    artifact.mkdir(parents=True)
    for file_name, data in files.items():
        (artifact / file_name).write_bytes(data)
    staging.record(artifact, root / f"{name}-sha256" / staging.SUMS)
    return artifact


def test_collect_copies_each_recorded_artifact_flat(tmp_path):
    staging = _staging()
    staged = tmp_path / "staged"
    _stage(staging, staged, "a-dist", {"a-1.whl": b"a", "a-1.tar.gz": b"as"})
    _stage(staging, staged, "b-dist", {"b-1.whl": b"b"})
    got = staging.collect(staged, tmp_path / "dist")
    assert sorted(got) == ["a-1.tar.gz", "a-1.whl", "b-1.whl"]
    assert (tmp_path / "dist" / "b-1.whl").read_bytes() == b"b"
    assert sorted(p.name for p in (tmp_path / "dist").iterdir()) == sorted(got)


@pytest.mark.parametrize(
    "spoil",
    ["changed", "unrecorded", "missing", "no-list", "list-alone", "clash", "nothing"],
)
def test_collect_refuses_anything_not_as_recorded_and_copies_nothing(tmp_path, spoil):
    staging = _staging()
    staged = tmp_path / "staged"
    staged.mkdir()
    if spoil != "nothing":
        artifact = _stage(staging, staged, "a-dist", {"a-1.whl": b"a"})
    if spoil == "changed":
        (artifact / "a-1.whl").write_bytes(b"tampered")
    elif spoil == "unrecorded":
        (artifact / "extra.whl").write_bytes(b"x")
    elif spoil == "missing":
        (artifact / "a-1.whl").unlink()
    elif spoil == "no-list":
        (staged / "b-dist").mkdir()
        (staged / "b-dist" / "b-1.whl").write_bytes(b"b")
    elif spoil == "list-alone":
        (staged / "c-dist-sha256").mkdir()
        (staged / "c-dist-sha256" / staging.SUMS).write_text(f"{'0' * 64}  c-1.whl\n")
    elif spoil == "clash":
        _stage(staging, staged, "b-dist", {"a-1.whl": b"other"})
    with pytest.raises(staging.StageError):
        staging.collect(staged, tmp_path / "dist")
    out = tmp_path / "dist"
    assert not out.exists() or not any(out.iterdir())


def test_collect_main_exits_1_on_a_changed_file(tmp_path, capsys):
    staging = _staging()
    staged = tmp_path / "staged"
    artifact = _stage(staging, staged, "a-dist", {"a-1.whl": b"a"})
    (artifact / "a-1.whl").write_bytes(b"b")
    argv = ["collect", "--staged", str(staged), "--out", str(tmp_path / "dist")]
    assert staging.main(argv) == 1
    assert "has SHA-256" in capsys.readouterr().err


def test_check_proves_a_downloaded_file_is_the_recorded_one(tmp_path):
    staging = _staging()
    artifact = _stage(staging, tmp_path, "w", {"x-1.whl": b"x", "y-1.whl": b"y"})
    sums = tmp_path / "w-sha256" / staging.SUMS
    fetched = tmp_path / "fetched"
    fetched.mkdir()
    (fetched / "x-1.whl").write_bytes((artifact / "x-1.whl").read_bytes())
    assert list(staging.check(sums, [fetched / "x-1.whl"])) == ["x-1.whl"]
    (fetched / "x-1.whl").write_bytes(b"swapped")
    with pytest.raises(staging.StageError, match="has SHA-256"):
        staging.check(sums, [fetched / "x-1.whl"])
    (fetched / "z-1.whl").write_bytes(b"z")
    with pytest.raises(staging.StageError, match="not recorded"):
        staging.check(sums, [fetched / "z-1.whl"])


def _release_gate():
    spec = importlib.util.spec_from_file_location(
        "release_gate_publish", _ROOT / "scripts" / "release_gate.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("strict", "code"), [(False, 0), (True, 2)])
def test_strict_refuses_an_alpha_with_a_run_not_green(tmp_path, monkeypatch, strict, code):
    """The cut ships an alpha with its failures listed; a publish (--strict) does not."""
    gate = _release_gate()
    monkeypatch.setattr(
        gate, "_judge", lambda *_: ([], [("integration-suite.yml", "completed failure url")])
    )
    argv = ["--version", "v0.1.0-alpha.600", "--branch", "release/v0.1.0-alpha.600"]
    argv += ["--sha", "a" * 40, "--out", str(tmp_path / "gate.md")]
    assert gate.main(argv + (["--strict"] if strict else [])) == code


@pytest.mark.parametrize(
    ("version", "code"),
    [("v0.1.0-alpha.600", 0), ("v0.1.0-beta.1", 2), ("v0.1.0-rc.1", 2), ("v0.1.0", 2)],
)
def test_the_full_set_gate_is_lenient_only_for_an_alpha(tmp_path, monkeypatch, version, code):
    """The full-set job's command (no --strict, maintainer 2026-12-10): an alpha with a run not
    green passes with it listed; every other version refuses."""
    gate = _release_gate()
    monkeypatch.setattr(
        gate, "_judge", lambda *_: ([], [("integration-suite.yml", "completed failure url")])
    )
    out = tmp_path / "gate.md"
    argv = ["--version", version, "--branch", f"release/{version}", "--sha", "a" * 40]
    assert gate.main(argv + ["--out", str(out)]) == code
    if code == 0:
        assert "integration-suite.yml" in out.read_text()


if __name__ == "__main__":
    pytest.main([__file__, "-q"])


# ── The provisa server on PyPI ───────────────────────────────────────────────────────────────


def test_the_provisa_server_wheels_go_to_pypi_after_the_notebook():
    """Maintainer 2026-12-01: the server is on PyPI again. Its platform wheels and sdist go up
    after provisa-notebook, which it pins at its own version, and before the release is undrafted."""
    orchestrator = _load("build-dmg.yml")["jobs"]
    job = orchestrator["publish-provisa-pypi"]
    assert "publish-pypi" in job["needs"]
    assert "publish-provisa-pypi" in orchestrator["publish"]["needs"]
    assert "provisa-notebook-dist" in str(orchestrator["publish-pypi"]["steps"])


def test_the_publish_leg_can_be_dispatched_to_publish_a_release_whose_leg_was_skipped():
    """A release whose publish leg was skipped is published by dispatching the leg on its version:
    its assets are already on the draft, so the dispatch verifies, undrafts and writes the index,
    reading no other run."""
    on = _load("release-publish.yml")[True]
    assert set(on["workflow_call"]["inputs"]) == {"version", "publish"}
    dispatch = on["workflow_dispatch"]["inputs"]
    assert set(dispatch) == {"version", "publish"}
    for name, kind in (("version", "string"), ("publish", "boolean")):
        assert dispatch[name]["type"] == kind, name
        assert dispatch[name]["required"] is True, name
        assert "default" not in dispatch[name], name
    assert _publish_job()["permissions"] == {"contents": "write"}
    # The orchestrator grants what the leg's jobs ask for: a nested job cannot exceed its caller.
    granted = _load("build-dmg.yml")["jobs"]["publish"]["permissions"]
    leg = _load("release-publish.yml")["jobs"]
    for body in leg.values():
        for scope, level in (body.get("permissions") or {}).items():
            assert granted.get(scope) in (level, "write"), (scope, level)


def test_the_macos_native_runtime_installs_uv_lock_versions():
    # Dry run 45076921053: an unconstrained pip install took deltalake 1.7.0 minutes after its
    # sdist went up, before its macOS wheel existed, and the source build failed to link.
    script = (_ROOT / "packaging" / "macos" / "build-dmg.sh").read_text()
    body = script.split("bundle_native_payload() {", 1)[1].split("\n}\n", 1)[0]
    assert "uv export --frozen" in body
    commands = body.replace("\\\n", " ").splitlines()
    exports = [c for c in commands if "uv export --frozen" in c]
    assert len(exports) == 1 and "--extra embedded" in exports[0], exports
    assert "--no-hashes" not in exports[0]
    # The hash-pinned export is installed with nothing resolved beyond it, so every package is
    # uv.lock's version.
    locked = [
        c.strip() for c in commands if '"$py" -m pip install' in c and "--require-hashes" in c
    ]
    assert locked == ['"$py" -m pip install --quiet --require-hashes --no-deps -r "$locked"']
    core = _load("release-macos.yml")["jobs"]["build-macos-core"]["steps"]
    names = [step.get("name") for step in core]
    assert names.index("Install uv") < names.index("Build and sign the app")
    uv_step = core[names.index("Install uv")]
    assert uv_step["uses"] == "./.github/actions/setup-python"


def test_the_macos_native_runtime_prunes_test_payload_before_signing():
    # Dry run 45212409648: notarization rejected joblib/test/data/*.gz (zlib pickles, not gzip),
    # which Apple could not unpack. Package test directories are pruned from the runtime and any
    # archive left that cannot be read fails the build, all before the runtime is signed.
    script = (_ROOT / "packaging" / "macos" / "build-dmg.sh").read_text()
    body = script.split("bundle_native_payload() {", 1)[1].split("\n}\n", 1)[0]
    prune = body.index('"$py" -I "${SCRIPT_DIR}/prune_runtime.py" "$site" || {')
    install = body.index('pip install --quiet --no-deps "$built_wheel"')
    import_check = body.index("import provisa, sqlite3, mcp_proxy")
    assert install < prune < import_check
    assert (_ROOT / "packaging" / "macos" / "prune_runtime.py").is_file()
    main_body = script.split("\nmain() {", 1)[1]
    assert main_body.index("bundle_native_payload") < main_body.index("sign_native_payload")


_SIZE_CHECK = _ROOT / ".github" / "actions" / "check-release-asset-size" / "check.sh"


def test_the_size_check_refuses_an_asset_of_2_gib_or_more(tmp_path):
    """alpha.513: `gh release upload` refused the core images archive with HTTP 422 "size must be
    less than 2147483648", which the dry run, uploading nothing, never met. The check fails at
    exactly that size and passes one byte under it (sparse files: no disk is written)."""
    import subprocess

    under, at = tmp_path / "under.tar.gz", tmp_path / "at.tar.gz"
    with under.open("wb") as f:
        f.truncate(2147483647)
    with at.open("wb") as f:
        f.truncate(2147483648)
    ok = subprocess.run(["bash", str(_SIZE_CHECK), str(under)], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    refused = subprocess.run(
        ["bash", str(_SIZE_CHECK), str(under), str(at)], capture_output=True, text=True
    )
    assert refused.returncode == 1
    assert f"::error::{at} is 2147483648 bytes" in refused.stdout
    missing = subprocess.run(
        ["bash", str(_SIZE_CHECK), str(tmp_path / "absent")], capture_output=True, text=True
    )
    assert missing.returncode == 1 and "no release asset file" in missing.stdout


def test_every_image_package_is_size_checked_before_a_dry_run_keeps_it():
    """A dry run attaches nothing, so each image job checks its assets' size itself, before the
    dry run's artifact upload: the core image jobs through package_core_images.sh, the others
    through the check action."""
    jobs = _load("release-prebuilt.yml")["jobs"]
    checked = {
        "package-trino-tier-images": "Upload Trino tier images tarball",
        "package-obs-images": "Upload obs images tarball",
        "package-demo-images": "Upload demo images tarball",
        "pull-images-core": "Upload trino image tarball",
        "pull-images-core-amd64": "Upload amd64 trino image tarball",
    }
    for job, upload in checked.items():
        names = [s.get("name") for s in jobs[job]["steps"]]
        uses = [s.get("uses") for s in jobs[job]["steps"]]
        check = uses.index("./.github/actions/check-release-asset-size")
        assert check < names.index(upload), job
    for job, arch in (("package-core-images", "arm64"), ("package-core-images-amd64", "amd64")):
        steps = jobs[job]["steps"]
        names = [s.get("name") for s in steps]
        package = names.index("Package as per-image assets under 2 GiB")
        assert "scripts/ci/package_core_images.sh" in steps[package]["run"], job
        assert f"core-assets-{arch}" in steps[package]["run"], job
        upload = next(
            i for i, s in enumerate(steps) if s.get("uses") == "actions/upload-artifact@v4"
        )
        assert package < upload, job
        assert steps[upload]["with"]["path"] == f"core-assets-{arch}/", job
    script = (_ROOT / "scripts" / "ci" / "package_core_images.sh").read_text()
    assert ".github/actions/check-release-asset-size/check.sh" in script


# --- a re-run publishes nothing twice (release 516, run 48795516364) ------------------------------
# The first run published some 516 artifacts (the Python runtime on PyPI, the demo and Spark
# connector images) before two PyPI jobs failed. The rebuilt release publishes the same versions:
# each publish step succeeds when the version is already there, and overwrites nothing.

_PUBLISHED_IMAGE = "scripts/ci/published_image.sh"


def _workflow_steps(name: str):
    jobs = yaml.safe_load((_WORKFLOWS / name).read_text())["jobs"]
    for job_name, job in jobs.items():
        for step in job.get("steps", []):
            yield job_name, job["steps"], step


def test_every_pypi_upload_skips_a_file_already_on_pypi():
    uploads = [
        (job, step)
        for job, _steps, step in _workflow_steps("build-dmg.yml")
        if "gh-action-pypi-publish" in str(step.get("uses", ""))
    ]
    assert len(uploads) == 4
    for job, step in uploads:
        assert step["with"].get("skip-existing") is True, job


@pytest.mark.parametrize(
    ("workflow", "job", "image"),
    [
        ("build-dmg.yml", "publish-demo-image", "provisa-demo"),
        ("release-publish.yml", "publish-engine-image", "provisa-trino-engine"),
        ("release-publish.yml", "publish-zaychik-image", "provisa-zaychik"),
    ],
)
def test_every_image_push_skips_a_version_already_published(workflow, job, image):
    steps = yaml.safe_load((_WORKFLOWS / workflow).read_text())["jobs"][job]["steps"]
    [check] = [s for s in steps if _PUBLISHED_IMAGE in str(s.get("run", ""))]
    assert check["id"] == "published"
    assert f"ghcr.io/simpleishard-llc/{image}:" in str(check["run"])
    pushes = [
        s
        for s in steps
        if "docker push" in str(s.get("run", "")) or "build-push-action" in str(s.get("uses", ""))
    ]
    assert pushes, f"{job} pushes no image"
    gate = "steps.published.outputs.present == 'false'"
    for push in pushes:
        assert steps.index(check) < steps.index(push)
        pushed = push.get("if", "") if "run" in push else str(push["with"].get("push", ""))
        assert gate in pushed or gate in str(push.get("if", "")), push.get("name")
    # The check reads the script from the job's own checkout.
    assert any("actions/checkout" in str(s.get("uses", "")) for s in steps[: steps.index(check)])


def test_no_workflow_pushes_an_image_without_the_published_check():
    for workflow in sorted(_WORKFLOWS.glob("*.yml")):
        for job, steps, step in _workflow_steps(workflow.name):
            text = str(step.get("run", ""))
            pushes_tag = "docker push" in text or (
                "build-push-action" in str(step.get("uses", ""))
                and str(step.get("with", {}).get("push", "false")) not in ("false", "False")
            )
            if not pushes_tag:
                continue
            tags = str(step.get("with", {}).get("tags", "")) + text
            if "inputs.version" not in tags and "$TAG" not in tags:
                continue  # not a release version's tag
            assert any(_PUBLISHED_IMAGE in str(s.get("run", "")) for s in steps), (
                f"{workflow.name}:{job} pushes a release tag with no published check"
            )


def _fake_docker(tmp_path: Path, script: str) -> dict[str, str]:
    import os

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/usr/bin/env bash\n" + script)
    docker.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


@pytest.mark.parametrize(
    ("docker", "code", "printed", "output"),
    [
        ("echo '\"sha256:abc\"'\n", 0, "present sha256:abc", "present=true"),
        ('echo "ERROR: ghcr.io/o/i:1: not found" >&2; exit 1\n', 0, "absent", "present=false"),
        ('echo "ERROR: unauthorized: authentication required" >&2; exit 1\n', 1, "", None),
    ],
)
def test_published_image_reads_the_registry_answer(tmp_path, docker, code, printed, output):
    import subprocess

    out = tmp_path / "github_output"
    env = {**_fake_docker(tmp_path, docker), "GITHUB_OUTPUT": str(out)}
    done = subprocess.run(
        ["bash", str(_ROOT / _PUBLISHED_IMAGE), "ghcr.io/o/i:1"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == code, done.stderr
    assert done.stdout.splitlines()[:1] == ([printed] if printed else [])
    if output is None:
        assert not out.exists()
    else:
        assert out.read_text().splitlines() == [output]
