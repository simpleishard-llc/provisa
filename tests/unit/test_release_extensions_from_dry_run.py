# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1f9a52-6d0e-4b7a-8e21-5f4b9c7d2a61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1989 (the commit that passed is the commit tagged, its packages built once): a release
publishes the extension packages its dry run built.

After 521 the cut tagged the packaged commit and, minutes later, the attach job filled the
provisa-pg-ext wheels it lacked from the previous release while build-pg-extensions.yml, started on
the tag, was still building them: a bumped pg-ext version could go out with the old wheels. And the
extension builds started on the tag built again what the dry run had built.

- "Release: package" starts build-pg-extensions.yml beside build-dmg.yml on the notes commit, as a
  dry run; the alpha nightly starts "Release: package", so its cut can use that run.
- The cut finds both dry runs before it tags. build-dmg.yml attaches the extension files those runs
  built (attach-extensions) before the draft is checked, build-pg-extensions.yml on the tag builds
  nothing and uploads the dry run's wheels to PyPI, and no DuckDB extension build runs on the tag.
- The attach job carries a pg-ext wheel from an earlier release only at this version's own number.
- A dry run keeps the files a publish takes 5 days, so a release that waits on its known issues
  can still publish them."""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from pathlib import Path

import yaml

from tests.unit.test_ci_workflow_structure import (
    _artifact,
    _attach_job,
    _attach_step,
    _published,
    _run_attach,
)

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
_DOWNLOAD = "actions/download-artifact@v4"
_ATTACH = "./.github/actions/attach-release-assets"
_PUBLISHING = (
    "${{ inputs.publish == true && github.ref_type == 'tag' && github.ref_name == inputs.version"
)
_FROM_RUN = "${{ inputs.publish_from_run || github.run_id }}"
_FROM_RUN_TOKEN = "${{ inputs.publish_from_run != '' && github.token || '' }}"
_NOT_A_RELEASE_BRANCH = "!startsWith(github.ref_name, 'release/')"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _on(workflow: dict) -> dict:
    return workflow.get("on") or workflow[True]


def _steps(job: dict) -> list[dict]:
    return job.get("steps") or []


def _names(step: dict) -> list[str]:
    given = step["with"]
    if "name" in given:
        return [given["name"]]
    return given["pattern"].strip("{}").split(",")


def _uploads(workflow: dict) -> list[tuple[str, dict]]:
    """(job, step) of every upload-artifact step of ``workflow``."""
    return [
        (job, step)
        for job, body in workflow["jobs"].items()
        for step in _steps(body)
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]


def _uploaded(workflow: dict) -> set[str]:
    return {re.sub(r"\$\{\{[^}]*\}\}", "*", s["with"]["name"]) for _, s in _uploads(workflow)}


# -- the attach job never carries another pg-ext version ------------------------------------------


def test_the_attach_step_never_carries_the_pg_ext_wheels_of_another_version(tmp_path):
    """pg-ext bumped to 0.4.0: the newest published release holds 0.3.0's wheel, which is not this
    release's. Nothing is carried and nothing is published."""
    (tmp_path / "assets").write_text("")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _published(
        tmp_path, 1, "v0.1.0-alpha.521", "provisa_pg_ext-0.3.0-py3-none-macosx_15_0_arm64.whl"
    )
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "provisa_pg_ext-*-py3-none-macosx_15_0_arm64.whl"],
        "11",
        "linux linux-dist\n",
        pg_ext_version="0.4.0",
    )
    assert result.returncode != 0
    assert "lacks provisa_pg_ext-0.4.0-py3-none-macosx_15_0_arm64.whl" in result.stdout
    assert (tmp_path / "assets").read_text().splitlines() == ["P-linux.AppImage"]
    assert "release download" not in (tmp_path / "log").read_text()


def test_the_attach_step_refuses_a_pg_ext_wheel_of_another_version_on_the_draft(tmp_path):
    (tmp_path / "assets").write_text("provisa_pg_ext_pg17-0.3.0-py3-none-macosx_15_0_arm64.whl\n")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "provisa_pg_ext_pg17-*-py3-none-macosx_15_0_arm64.whl"],
        "11",
        "linux linux-dist\n",
        pg_ext_version="0.4.0",
    )
    assert result.returncode != 0
    assert "lacks provisa_pg_ext_pg17-0.4.0-py3-none-macosx_15_0_arm64.whl" in result.stdout


def test_the_attach_step_takes_the_pg_ext_wheels_of_this_version_on_the_draft(tmp_path):
    """attach-extensions put the dry run's wheels on the draft first: nothing is carried."""
    wheel = "provisa_pg_ext-0.4.0-py3-none-macosx_15_0_arm64.whl"
    (tmp_path / "assets").write_text(f"{wheel}\n")
    _artifact(tmp_path, "11", "linux-dist", "P-linux.AppImage")
    _published(tmp_path, 1, "v0.1.0-alpha.521", wheel.replace("0.4.0", "0.3.0"))
    result = _run_attach(
        tmp_path,
        ["P-linux.AppImage", "provisa_pg_ext-*-py3-none-macosx_15_0_arm64.whl"],
        "11",
        "linux linux-dist\n",
        pg_ext_version="0.4.0",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "release download" not in (tmp_path / "log").read_text()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # nosec B603 B607 - git, fixed argv
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def test_the_attach_job_reads_the_pg_ext_version_at_the_tag(tmp_path):
    """A hand dispatch runs on another ref than the tag: the version is the tag's own."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "user.email", "t@example.com")
    _git(origin, "config", "user.name", "t")
    pyproject = origin / "packaging" / "pg-ext" / "pyproject.toml"
    pyproject.parent.mkdir(parents=True)
    pyproject.write_text('[project]\nname = "provisa-pg-ext"\nversion = "0.4.0"\n')
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "pg-ext 0.4.0")
    _git(origin, "tag", "-a", "v9.9.9-alpha.1", "-m", "v9.9.9-alpha.1")
    pyproject.write_text('[project]\nname = "provisa-pg-ext"\nversion = "0.5.0"\n')
    _git(origin, "commit", "-qam", "pg-ext 0.5.0")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--depth=1", f"file://{origin}", str(clone))
    [step] = [s for s in _steps(_attach_job()) if s.get("id") == "pg-ext"]
    output = tmp_path / "output"
    done = subprocess.run(  # nosec B603 B607 - the step's own script, a fixed bash argv
        ["bash", "-e", "-c", step["run"]],
        cwd=clone,
        env={**os.environ, "TAG": "v9.9.9-alpha.1", "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert output.read_text() == "version=0.4.0\n"
    assert step["env"] == {"TAG": "${{ inputs.version }}"}
    assert _attach_step()["env"]["PG_EXT_VERSION"] == "${{ steps.pg-ext.outputs.version }}"
    order = [s.get("id") for s in _steps(_attach_job())]
    assert order.index("pg-ext") < order.index("attach")


# -- build-dmg.yml attaches the extension files the dry runs built --------------------------------


def _release() -> dict:
    return _load("build-dmg.yml")


def test_the_release_names_the_pg_ext_dry_run_and_checks_it_with_the_others():
    workflow = _release()
    given = _on(workflow)["workflow_dispatch"]["inputs"]["pg_ext_from_run"]
    assert given["type"] == "string" and given["default"] == ""
    source = workflow["jobs"]["publish-source"]
    [check] = [s for s in _steps(source) if s.get("id") == "source"]
    assert check["env"]["PG_EXT_RUN"] == "${{ inputs.pg_ext_from_run }}"
    assert '--pg-ext-run "$PG_EXT_RUN"' in check["run"]
    assert source["outputs"]["pg_ext"] == "${{ steps.source.outputs.pg_ext }}"


def test_the_release_attaches_the_extension_files_the_dry_runs_built_before_the_draft_check():
    jobs = _release()["jobs"]
    job = jobs["attach-extensions"]
    assert set(job["needs"]) == {"full-set", "publish-source"}
    assert job["if"] == (
        _PUBLISHING + " && !cancelled() && inputs.publish_from_run != ''"
        " && needs.full-set.result == 'success' && needs.publish-source.result == 'success' }}"
    )
    assert job["permissions"] == {"contents": "write", "actions": "read"}
    downloads = {s["with"]["run-id"]: s for s in _steps(job) if s.get("uses") == _DOWNLOAD}
    duckdb = downloads.pop("${{ needs.publish-source.outputs.installed }}")
    pg_ext = downloads.pop("${{ needs.publish-source.outputs.pg_ext }}")
    assert downloads == {}
    for step in (duckdb, pg_ext):
        assert step["with"]["github-token"] == "${{ github.token }}"

    labels = [
        m["label"]
        for m in _load("build-duckdb-extensions.yml")["jobs"]["mirror"]["strategy"]["matrix"][
            "include"
        ]
    ]
    assert set(_names(duckdb)) == {
        *(f"provisa-duckdb-ext-{label}" for label in labels),
        "provisa-duckdb-ext-sbom",
    }
    pg = _load("build-pg-extensions.yml")["jobs"]
    bundles = [m["bundle"] for m in pg["unix"]["strategy"]["matrix"]["include"]]
    assert set(_names(pg_ext)) == {
        *(f"provisa-pg-ext-{bundle}" for bundle in bundles),
        "provisa-pg-ext-windows-x64",
        "provisa-pg-ext-wheels",
        "provisa-pg-ext-sbom",
    }
    # Each name is one its workflow uploads on a dry run.
    assert set(_names(duckdb)) <= {
        n.replace("*", label)
        for n in _uploaded(_load("build-duckdb-extensions.yml"))
        for label in labels
    }
    assert set(_names(pg_ext)) <= {
        n.replace("*", b)
        for n in _uploaded(_load("build-pg-extensions.yml"))
        for b in (*bundles, "windows-x64")
    }

    [attach] = [s for s in _steps(job) if s.get("uses") == _ATTACH]
    assert attach["with"]["tag"] == "${{ inputs.version }}"
    files = attach["with"]["files"].split()
    for wanted in (
        "provisa-duckdb-ext-osx-arm64.tar.gz",
        "provisa-duckdb-ext-osx-arm64.tar.gz.sha256",
        "provisa-duckdb-ext-sbom.cdx.json",
        "provisa-duckdb-ext-cve-report.json",
        "provisa-pg-ext-linux-x64-pg17.tar.gz",
        "provisa-pg-ext-linux-x64-pg17.tar.gz.sha256",
        "provisa_pg_ext-0.4.0-py3-none-win_amd64.whl",
        "provisa_pg_ext_pg17-0.4.0-py3-none-manylinux_2_35_x86_64.whl",
        "provisa-pg-ext-sbom.cdx.json",
        "provisa-pg-ext-cve-report.json",
    ):
        assert any(fnmatch.fnmatchcase(wanted, f.rsplit("/", 1)[-1]) for f in files), wanted

    # The pg-ext wheels are on the draft before the attach job checks it holds every asset.
    attach_job = jobs["attach-from-run"]
    assert "attach-extensions" in attach_job["needs"]
    assert "needs.attach-extensions.result == 'success'" in attach_job["if"]
    assert "attach-extensions" in jobs["publish"]["needs"]


def test_both_extension_workflows_keep_their_reports_for_the_release():
    for name, artifact, sbom in (
        ("build-duckdb-extensions.yml", "provisa-duckdb-ext-sbom", "provisa-duckdb-ext"),
        ("build-pg-extensions.yml", "provisa-pg-ext-sbom", "provisa-pg-ext"),
    ):
        [step] = [s for _, s in _uploads(_load(name)) if s["with"]["name"] == artifact]
        assert set(step["with"]["path"].split()) == {
            f"sbom/{sbom}-sbom.cdx.json",
            f"sbom/{sbom}-cve-report.json",
        }, name
        assert step["with"]["if-no-files-found"] == "error"


def test_a_full_build_on_the_tag_attaches_its_own_duckdb_extensions():
    """The cut no longer starts build-duckdb-extensions.yml on the tag: a release that builds
    instead of publishing its dry run attaches the DuckDB extension files from its own call."""
    leg = _load("release-prebuilt.yml")["jobs"]["duckdb-extensions"]
    assert leg["with"] == {"publish": "${{ inputs.publish }}"}


# -- build-pg-extensions.yml on the tag publishes the dry run's wheels ----------------------------


def test_the_pg_ext_release_builds_nothing_and_publishes_its_dry_runs_wheels():
    workflow = _load("build-pg-extensions.yml")
    given = _on(workflow)["workflow_dispatch"]["inputs"]["publish_from_run"]
    assert given["type"] == "string" and given["default"] == ""
    assert workflow["permissions"] == {"contents": "write", "actions": "read"}
    jobs = workflow["jobs"]
    for job in ("extras", "unix", "windows", "wheel"):
        assert "inputs.publish_from_run == ''" in jobs[job]["if"], job

    check = jobs["from-run"]
    assert check["if"] == "inputs.publish_from_run != ''"
    [judge] = [s for s in _steps(check) if "publish_from_run.py pg-ext" in str(s.get("run"))]
    assert " ".join(judge["run"].replace("\\\n", " ").split()).endswith(
        'python3 scripts/ci/publish_from_run.py pg-ext --run "$FROM_RUN" --version "$GITHUB_REF_NAME"'
        ' --repo "$GITHUB_REPOSITORY" --sha "$GITHUB_SHA"'
    )
    assert judge["env"]["FROM_RUN"] == "${{ inputs.publish_from_run }}"
    assert 'if [ "$PUBLISHING" != true ]' in judge["run"]
    assert judge["env"]["PUBLISHING"] == "${{ inputs.publish && github.ref_type == 'tag' }}"

    verify = jobs["verify-published"]
    assert set(verify["needs"]) == {"wheel", "from-run"}
    assert verify["if"] == (
        "${{ !cancelled() && (needs.wheel.result == 'success' || needs.from-run.result == 'success') }}"
    )
    downloads = [s for s in _steps(verify) if s.get("uses") == _DOWNLOAD]
    for step in downloads:
        assert step["with"]["run-id"] == _FROM_RUN
        assert step["with"]["github-token"] == _FROM_RUN_TOKEN
    [wheels] = [s for s in downloads if s["with"]["name"] == "provisa-pg-ext-wheels"]
    assert wheels["if"] == "${{ !inputs.publish || inputs.publish_from_run != '' }}"
    [install] = [s for s in _steps(verify) if "gh release download" in str(s.get("run"))]
    assert install["env"]["FROM_DRAFT"] == "${{ inputs.publish && inputs.publish_from_run == '' }}"
    assert 'if [ "$FROM_DRAFT" = true ]' in install["run"]

    pypi = jobs["publish-pypi"]
    assert pypi["if"].startswith("${{ inputs.publish && !cancelled() && ")
    [staged] = [s for s in _steps(pypi) if s.get("uses") == _DOWNLOAD]
    assert staged["with"]["run-id"] == _FROM_RUN
    assert staged["with"]["github-token"] == _FROM_RUN_TOKEN


def test_a_pg_ext_dry_run_on_a_release_branch_saves_no_cache():
    """Only that branch could read it, as only a tag reads a tag's (Integration suite run
    51464088022: one release's pg-ext entries took 7 GB of the repository's 10 GB)."""
    saves = [
        (job, step)
        for job, body in _load("build-pg-extensions.yml")["jobs"].items()
        for step in _steps(body)
        if str(step.get("uses", "")).startswith("actions/cache/save@")
    ]
    assert saves
    for job, step in saves:
        terms = [t.strip() for t in " ".join(str(step["if"]).split()).split("&&")]
        assert _NOT_A_RELEASE_BRANCH in terms, (job, step.get("name"))


# -- the cut, packaging and the nightly ------------------------------------------------------------


def _run_text(name: str, job: str) -> str:
    return "\n".join(str(s.get("run", "")) for s in _steps(_load(name)["jobs"][job]))


def test_packaging_builds_the_pg_ext_wheels_beside_the_release_build():
    text = _run_text("release-package.yml", "package")
    push = text.index('git push origin "HEAD:refs/heads/release/$VERSION"')
    pg_ext = text.index(
        'gh workflow run build-pg-extensions.yml --ref "release/$VERSION" -f publish=false'
    )
    assert push < pg_ext


def test_the_cut_publishes_both_dry_runs_and_builds_no_extension_on_the_tag():
    steps = _steps(_load("release-cut.yml")["jobs"]["cut"])
    [found] = [s for s in steps if "publish_from_run.py dry-runs" in str(s.get("run"))]
    [publish] = [s for s in steps if "gh workflow run" in str(s.get("run"))]
    assert publish["env"]["PG_EXT_RUN"] == f"${{{{ steps.{found['id']}.outputs.pg_ext_run }}}}"
    run = " ".join(publish["run"].split())
    assert (
        'gh workflow run build-dmg.yml --ref "$VERSION" -f version="$VERSION" -f publish=true'
        ' -f publish_from_run="$RUNS" -f pg_ext_from_run="$PG_EXT_RUN"'
    ) in run
    assert (
        'gh workflow run build-pg-extensions.yml --ref "$VERSION" -f publish=true'
        ' -f publish_from_run="$PG_EXT_RUN"'
    ) in run
    assert "build-duckdb-extensions" not in run


def test_the_nightly_packages_its_alpha_so_the_cut_can_use_the_dry_run():
    [start] = [
        s
        for s in _steps(_load("alpha-nightly.yml")["jobs"]["start"])
        if "gh workflow run" in str(s.get("run"))
    ]
    run = start["run"]
    assert "gh workflow run build-dmg.yml" not in run
    assert 'gh workflow run release-package.yml --ref "release/$VERSION" -f version="$VERSION"' in (
        run
    )
    # The suites first, then the notes commit: every suite runs on one commit, which the
    # documentation-only notes commit inherits at the cut.
    lines = run.splitlines()
    loop = next(i for i, line in enumerate(lines) if 'gh workflow run "$workflow"' in line)
    package = next(i for i, line in enumerate(lines) if "release-package.yml" in line)
    assert loop < package
    assert '[ "$workflow" = build-dmg.yml ] && continue' in run


# -- a dry run keeps what a publish takes for 5 days -----------------------------------------------


def _release_workflows() -> list[str]:
    """build-dmg.yml, each workflow it or one of those calls, and build-pg-extensions.yml."""
    names = ["build-dmg.yml"]
    for name in names:
        for called in re.findall(
            r"uses: \./\.github/workflows/([\w.-]+)", (WORKFLOWS / name).read_text()
        ):
            if called not in names:
                names.append(called)
    return [*names, "build-pg-extensions.yml"]


def _taken_by_a_publish() -> list[str]:
    """Every artifact a release publishing a dry run downloads from it."""
    taken = [
        line.split()[1] for line in _attach_step()["env"]["ARTIFACTS"].splitlines() if line.strip()
    ]
    for body in _release()["jobs"].values():
        for step in _steps(body):
            if step.get("uses") == _DOWNLOAD and "needs.publish-source.outputs." in str(
                step["with"].get("run-id", "")
            ):
                taken += _names(step)
    for step in _steps(_load("build-pg-extensions.yml")["jobs"]["publish-pypi"]):
        if step.get("uses") == _DOWNLOAD:
            taken += _names(step)
    return taken


def test_a_dry_run_keeps_the_files_a_publish_takes_five_days_and_nothing_else():
    taken = _taken_by_a_publish()
    for wanted in ("jdbc-jar", "python-client-dist-sha256", "demo-image-amd64", "provisa-sbom"):
        assert wanted in taken, wanted
    for name in _release_workflows():
        for job, step in _uploads(_load(name)):
            artifact = re.sub(r"\$\{\{[^}]*\}\}", "*", step["with"]["name"])
            kept = step["with"].get("retention-days")
            needed = any(
                fnmatch.fnmatchcase(artifact, t) or fnmatch.fnmatchcase(t, artifact) for t in taken
            )
            where = f"{name}:{job}:{artifact}"
            assert (kept == 5) is needed, (where, kept)


def test_every_job_that_downloads_another_runs_artifacts_may_read_actions():
    """A job's own permissions replace the workflow's: one downloading another run's artifacts
    (run-id) must hold actions: read itself, or inherit it from a workflow that grants it."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text())
        granted = workflow.get("permissions")
        for job, body in (workflow.get("jobs") or {}).items():
            if not any(
                s.get("uses") == _DOWNLOAD and "run-id" in (s.get("with") or {})
                for s in _steps(body)
            ):
                continue
            held = body.get("permissions", granted)
            if held is None and "workflow_call" in _on(workflow):
                continue  # a called workflow's job holds what its caller grants
            assert isinstance(held, dict) and held.get("actions") in ("read", "write"), (
                f"{path.name}:{job}"
            )
