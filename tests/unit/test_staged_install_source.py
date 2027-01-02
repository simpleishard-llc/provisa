# Copyright (c) 2026 Kenneth Stott
# Canary: 4dfae978-4e08-4c1b-bd28-7061a2a1a8b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1989 (amended 2026-12-08, PUBLISH ONLY WHAT PASSED): the install test installs the run's own
built files from a pip index on the runner, each checked against the SHA-256 its build recorded,
never from PyPI. scripts/ci/stage_local_registries.py and the workflows that use it."""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
INSTALL_LEG = WORKFLOWS / "release-install-host.yml"
ACTION = REPO / ".github" / "actions" / "local-pip-index" / "action.yml"
SCRIPT = "scripts/ci/stage_local_registries.py"

#: Each wheel artifact the install takes, and the job that builds and uploads it.
PRODUCERS = {
    "provisa-wheel-${{ matrix.label }}-dist": ("release-packages.yml", "build-provisa-wheel"),
    "provisa-notebook-dist": ("release-packages.yml", "build-provisa-notebook"),
    "provisa-duckdb-ext-wheels": ("build-duckdb-extensions.yml", "wheel"),
}
INSTALLED = (
    "provisa-wheel-linux-x86_64-dist",
    "provisa-notebook-dist",
    "provisa-duckdb-ext-wheels",
)


def _module():
    spec = importlib.util.spec_from_file_location("stage_local_registries", REPO / SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


stage = _module()


def _jobs(path: Path) -> dict:
    return yaml.safe_load(path.read_text())["jobs"]


def _runs(steps: list[dict]) -> list[str]:
    # A run block's lines, its continuation backslashes joined, as one line.
    return [" ".join(str(s.get("run", "")).replace("\\\n", " ").split()) for s in steps]


def _wheel(directory: Path, name: str, body: bytes = b"wheel") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(body)
    return path


# --- the script ---------------------------------------------------------------------------------


def test_record_then_verify_accepts_the_recorded_files(tmp_path):
    files = tmp_path / "dist"
    _wheel(files, "provisa-1.0-py3-none-any.whl")
    _wheel(files, "provisa-1.0.tar.gz", b"sdist")
    sums = tmp_path / "sha256" / "SHA256SUMS"
    stage.record(files, sums)
    lines = sums.read_text().splitlines()
    digest = hashlib.sha256(b"wheel").hexdigest()
    assert f"{digest}  provisa-1.0-py3-none-any.whl" in lines
    assert len(lines) == 2
    assert stage.verify(files, sums) == {
        "provisa-1.0-py3-none-any.whl": digest,
        "provisa-1.0.tar.gz": hashlib.sha256(b"sdist").hexdigest(),
    }


def test_record_takes_only_the_named_files(tmp_path):
    files = tmp_path / "dist"
    named = _wheel(files, "provisa-1.0-py3-none-any.whl")
    _wheel(files, "other.txt", b"not uploaded")
    sums = tmp_path / "SHA256SUMS"
    stage.record(files, sums, [named])
    assert [line.split()[1] for line in sums.read_text().splitlines()] == [named.name]


def test_record_refuses_an_empty_directory(tmp_path):
    (tmp_path / "dist").mkdir()
    with pytest.raises(stage.StageError, match="no file to record"):
        stage.record(tmp_path / "dist", tmp_path / "SHA256SUMS")


@pytest.mark.parametrize("command", ["record", "sizes"])
def test_a_file_over_the_pypi_limit_fails_and_is_named_with_its_size(tmp_path, capsys, command):
    """Release 525: PyPI refused the provisa wheel (107,143,325 bytes) at the upload, after a green
    dry run. Every job that builds a file for PyPI names it to one of these commands. The limit
    itself passes, one byte more fails (sparse files: no disk is written)."""
    files = tmp_path / "dist"
    at = _wheel(files, "at-1.0-py3-none-any.whl")
    with at.open("wb") as f:
        f.truncate(95_000_000)
    options = ["--sums", str(tmp_path / "sha256" / "SHA256SUMS")] if command == "record" else []
    argv = [command, "--root", str(files), *options]
    assert stage.main(argv) == 0
    assert "95000000 bytes  at-1.0-py3-none-any.whl" in capsys.readouterr().out
    over = _wheel(files, "over-1.0-py3-none-any.whl")
    with over.open("wb") as f:
        f.truncate(95_000_001)
    assert stage.main(argv) == 1
    refused = capsys.readouterr().err
    assert "::error::" in refused and "over-1.0-py3-none-any.whl is 95000001 bytes" in refused
    assert "at-1.0" not in refused


def test_the_python_runtime_wheels_are_size_checked_before_they_are_kept():
    """The one PyPI upload whose files carry their digests from a pin, not from ``record``."""
    steps = _jobs(WORKFLOWS / "release-python-runtime.yml")["package-python-runtime"]["steps"]
    check = _runs(steps).index(f"python3 {SCRIPT} sizes --root dist-python-runtime")
    keep = [s.get("name") for s in steps].index("Upload wheels")
    assert check < keep


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: (d / "a.whl").unlink(), "recorded but missing"),
        (lambda d: (d / "b.whl").write_bytes(b"extra"), "not recorded"),
        (lambda d: (d / "a.whl").write_bytes(b"changed"), "has SHA-256"),
    ],
)
def test_verify_fails_on_a_missing_unrecorded_or_changed_file(tmp_path, change, message):
    files = tmp_path / "dist"
    _wheel(files, "a.whl")
    stage.record(files, files / stage.SUMS)
    change(files)
    with pytest.raises(stage.StageError, match=message):
        stage.verify(files)


def test_verify_fails_without_a_recorded_list(tmp_path):
    _wheel(tmp_path / "dist", "a.whl")
    with pytest.raises(stage.StageError, match="no recorded digest"):
        stage.verify(tmp_path / "dist")
    assert stage.main(["verify", "--root", str(tmp_path / "dist")]) == 1


def test_pip_index_lays_out_pep503_with_hash_fragments(tmp_path):
    own = tmp_path / "first-party"
    _wheel(own, "provisa-1.0-cp312-cp312-manylinux_2_28_x86_64.whl", b"provisa")
    _wheel(own, "provisa_notebook-1.0-py3-none-any.whl", b"notebook")
    stage.record(own, own / stage.SUMS)
    closure = tmp_path / "closure"
    # pip wheel copies the run's own files into the closure as well: the same bytes.
    _wheel(closure, "provisa_notebook-1.0-py3-none-any.whl", b"notebook")
    _wheel(closure, "Foo_Bar-2.0-py3-none-any.whl", b"foo")
    out = tmp_path / "index"
    listed = stage.pip_index(own, closure, out)
    assert listed == {
        "foo-bar": ["Foo_Bar-2.0-py3-none-any.whl"],
        "provisa": ["provisa-1.0-cp312-cp312-manylinux_2_28_x86_64.whl"],
        "provisa-notebook": ["provisa_notebook-1.0-py3-none-any.whl"],
    }
    page = (out / "simple" / "foo-bar" / "index.html").read_text()
    assert (
        f'href="Foo_Bar-2.0-py3-none-any.whl#sha256={hashlib.sha256(b"foo").hexdigest()}"' in page
    )
    root = (out / "simple" / "index.html").read_text()
    assert all(f'href="{name}/"' in root for name in listed)
    # The laid-out index carries its own list, and checks clean against it.
    recorded = stage.verify(out)
    assert "simple/provisa/provisa-1.0-cp312-cp312-manylinux_2_28_x86_64.whl" in recorded


def test_pip_index_refuses_a_first_party_wheel_that_is_not_the_runs(tmp_path):
    own = tmp_path / "first-party"
    _wheel(own, "provisa_notebook-1.0-py3-none-any.whl", b"built by this run")
    stage.record(own, own / stage.SUMS)
    closure = tmp_path / "closure"
    _wheel(closure, "provisa_notebook-1.0-py3-none-any.whl", b"from PyPI")
    with pytest.raises(stage.StageError, match="not this run's own files.*provisa_notebook"):
        stage.pip_index(own, closure, tmp_path / "index")
    assert not (tmp_path / "index").exists()


def test_pip_index_checks_the_runs_wheels_first(tmp_path):
    own = tmp_path / "first-party"
    _wheel(own, "provisa-1.0-py3-none-any.whl")
    stage.record(own, own / stage.SUMS)
    (own / "provisa-1.0-py3-none-any.whl").write_bytes(b"swapped")
    (tmp_path / "closure").mkdir()
    with pytest.raises(stage.StageError, match="has SHA-256"):
        stage.pip_index(own, tmp_path / "closure", tmp_path / "index")


def test_project_names_are_pep503_normalized():
    assert stage.project("provisa_duckdb_ext-0.4.1-py3-none-manylinux_2_28_x86_64.whl") == (
        "provisa-duckdb-ext"
    )
    with pytest.raises(stage.StageError):
        stage.project("provisa-1.0.tar.gz")


# --- the builds record each file's SHA-256 ------------------------------------------------------


@pytest.mark.parametrize("artifact", list(PRODUCERS))
def test_each_wheel_build_uploads_its_recorded_sha256_beside_it(artifact):
    """The build job records its files' SHA-256 and keeps the list as the `<artifact>-sha256`
    artifact, separate from the files themselves (the directory PyPI is given holds only
    packages), from the same directory and files it uploads."""
    workflow, job = PRODUCERS[artifact]
    steps = _jobs(WORKFLOWS / workflow)[job]["steps"]
    uploads = {
        s["with"]["name"]: (i, s)
        for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    }
    files_at, files = uploads[artifact]
    sums_at, sums = uploads[f"{artifact}-sha256"]
    assert sums["with"]["path"] == "sha256/SHA256SUMS"
    assert sums["with"]["if-no-files-found"] == "error"
    runs = _runs(steps)
    (record,) = [i for i, r in enumerate(runs) if f"{SCRIPT} record" in r]
    assert record < sums_at and record < files_at
    root = re.search(r"--root (\S+)", runs[record]).group(1)
    assert "--sums sha256/SHA256SUMS" in runs[record]
    uploaded = files["with"]["path"].rstrip("/")
    # The recorded files are the uploaded ones: the same directory, or the same named files in it.
    assert uploaded == root or runs[record].endswith(f" {uploaded}")


# --- the install takes them from a local pip index only ----------------------------------------


def test_the_index_job_checks_every_wheel_against_its_recorded_sha256_before_using_it():
    job = _jobs(INSTALL_LEG)["local-pip-index"]
    # On a release too: every PyPI upload needs the install green (REQ-1989, amended 2026-12-08).
    assert "if" not in job
    steps = job["steps"]
    runs = _runs(steps)
    (check,) = [i for i, r in enumerate(runs) if f"{SCRIPT} verify" in r]
    assert '--root "artifacts/$name" --sums "artifacts/$name-sha256/SHA256SUMS"' in runs[check]
    assert all(name in runs[check] for name in INSTALLED)
    laid_out = next(i for i, r in enumerate(runs) if "mkdir first-party" in r)
    assert check < laid_out
    for artifact in INSTALLED:
        assert f"artifacts/{artifact}/" in runs[laid_out], artifact
    recorded = next(i for i, r in enumerate(runs) if f"{SCRIPT} record --root first-party" in r)
    closure = next(i for i, r in enumerate(runs) if "pip wheel --wheel-dir closure" in r)
    index = next(i for i, r in enumerate(runs) if f"{SCRIPT} pip-index" in r)
    assert laid_out < recorded < closure < index
    assert "--first-party first-party --closure closure --out local-pip-index" in runs[index]
    (upload,) = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert upload["with"]["name"] == "local-pip-index"
    assert upload["with"]["path"] == "local-pip-index/"


def test_the_index_job_asks_no_index_for_a_first_party_requirement():
    """The run's own wheels are named as files; the DuckDB extension requirements the service
    stages, all first-party since provisa-duckdb-ext carries DuckDB's core extensions, are fetched
    with --no-index from the run's wheels alone."""
    runs = _runs(_jobs(INSTALL_LEG)["local-pip-index"]["steps"])
    (fetch,) = [r for r in runs if "pip wheel --wheel-dir closure" in r]
    assert 'pip wheel --wheel-dir closure "${provisa}[embedded]" "$notebook"' in fetch
    assert "pip install --quiet --no-index --find-links closure" in fetch
    assert "from provisa.federation.duckdb_extensions import wheel_requirements" in fetch
    assert (
        '"$py" -m pip download --no-deps --only-binary=:all: --no-index'
        ' --find-links first-party --dest closure "$req"' in fetch
    )
    assert fetch.count("pip download") == 1


def test_the_install_reads_only_the_checked_local_index():
    jobs = _jobs(INSTALL_LEG)
    job = jobs["install-host"]
    assert job["needs"] == ["local-pip-index", "pgwire-bundles"]
    steps = job["steps"]
    runs = _runs(steps)
    (served,) = [
        i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/local-pip-index"
    ]
    assert steps[served]["id"] == "index"
    assert steps[served]["with"]["dir"] == "local-pip-index"
    fetched = next(
        i for i, s in enumerate(steps) if (s.get("with") or {}).get("name") == "local-pip-index"
    )
    assert fetched < served
    install = next(i for i, r in enumerate(runs) if "scripts/install-host.sh" in r)
    assert served < install
    url = "${{ steps.index.outputs.url }}"
    env = steps[install]["env"]
    assert env["PIP_INDEX_URL"] == url and env["UV_DEFAULT_INDEX"] == url
    assert runs[install].startswith(
        "sudo --preserve-env=GITHUB_TOKEN,PIP_INDEX_URL,UV_DEFAULT_INDEX,PROVISA_PGWIRE_BUNDLE_SEED scripts/install-host.sh "
    )
    # No second source: no extra index, no PyPI, anywhere in the install job.
    text = INSTALL_LEG.read_text().split("\n  install-host:\n", 1)[1]
    for other in ("EXTRA_INDEX", "extra-index-url", "UV_INDEX:", "UV_INDEX_URL", "pypi.org"):
        assert other not in text, other
    # The wheels the install takes are the checked index's, never an artifact's directly.
    laid = next(i for i, r in enumerate(runs) if "provisa-trino-plugins-${VERSION}" in r)
    assert served < laid < install
    copies = [c for c in runs[laid].split(" cp ") if ".whl" in c]
    assert len(copies) == 3 and all(c.startswith("local-pip-index/simple/") for c in copies)
    for step in steps:
        pattern = str((step.get("with") or {}).get("pattern", ""))
        assert not any(name in pattern for name in INSTALLED), step.get("name")


def test_the_installed_service_gets_the_same_index():
    """Whatever the service runs pip for reads the same index: a systemd drop-in for the unit
    install-host.sh writes gives it PIP_INDEX_URL, before install-host.sh starts it."""
    steps = _jobs(INSTALL_LEG)["install-host"]["steps"]
    runs = _runs(steps)
    service = re.search(
        r'^INSTALL_HOST_SERVICE="(\w+)"', (REPO / "scripts" / "install-host.sh").read_text(), re.M
    )
    assert service
    (drop_in,) = [i for i, r in enumerate(runs) if ".service.d/" in r]
    assert f"/etc/systemd/system/{service.group(1)}.service.d/local-pip-index.conf" in runs[drop_in]
    assert "Environment=PIP_INDEX_URL=%s" in runs[drop_in]
    assert steps[drop_in]["env"]["URL"] == "${{ steps.index.outputs.url }}"
    install = next(i for i, r in enumerate(runs) if "scripts/install-host.sh" in r)
    assert drop_in < install


def test_the_local_index_action_checks_before_it_serves_on_loopback():
    action = yaml.safe_load(ACTION.read_text())
    steps = action["runs"]["steps"]
    runs = _runs(steps)
    assert runs[0] == f'python3 {SCRIPT} verify --root "$DIR"'
    assert "python3 -m http.server --bind 127.0.0.1" in runs[1]
    assert 'echo "url=$url" >> "$GITHUB_OUTPUT"' in runs[1]
    # Not the job's environment: a later step's tooling (the smoke check's uv sync) keeps its own.
    assert "GITHUB_ENV" not in ACTION.read_text()
    assert action["outputs"]["url"]["value"] == "${{ steps.serve.outputs.url }}"


def _upload_artifact(source: Path, target: Path) -> None:
    """What actions/upload-artifact keeps of ``source``: every file but a hidden one
    (include-hidden-files defaults to false)."""
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        if path.is_file() and not any(part.startswith(".") for part in relative.parts):
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            (target / relative).write_bytes(path.read_bytes())


def test_a_hidden_file_in_the_dist_is_never_recorded_so_the_uploaded_artifact_collects(tmp_path):
    # Release 516 (run 48795516364): uv build writes dist/.gitignore, record listed it, the upload
    # dropped it, and collect refused "provisa-pyspark-dist/.gitignore is recorded but missing".
    dist = tmp_path / "build" / "dist"
    _wheel(dist, "provisa_pyspark-1.0-py3-none-any.whl")
    _wheel(dist, "provisa_pyspark-1.0.tar.gz", b"sdist")
    (dist / ".gitignore").write_text("*\n")
    sums = tmp_path / "build" / "sha256" / stage.SUMS
    stage.record(dist, sums)
    assert sorted(line.split()[1] for line in sums.read_text().splitlines()) == [
        "provisa_pyspark-1.0-py3-none-any.whl",
        "provisa_pyspark-1.0.tar.gz",
    ]
    staged = tmp_path / "staged"
    _upload_artifact(dist, staged / "provisa-pyspark-dist")
    _upload_artifact(sums.parent, staged / "provisa-pyspark-dist-sha256")
    collected = stage.collect(staged, tmp_path / "out")
    assert sorted(collected) == [
        "provisa_pyspark-1.0-py3-none-any.whl",
        "provisa_pyspark-1.0.tar.gz",
    ]
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == sorted(collected)


def test_record_refuses_a_named_hidden_file(tmp_path):
    hidden = _wheel(tmp_path / "dist", ".gitignore", b"*\n")
    with pytest.raises(stage.StageError, match="hidden"):
        stage.record(tmp_path / "dist", tmp_path / stage.SUMS, [hidden])


def test_a_hidden_file_a_list_recorded_before_the_fix_names_is_not_missing(tmp_path):
    # Release 516's own lists (run 48795516364) name dist/.gitignore: publishing that run's builds
    # (build-dmg.yml publish_from_run) checks them, and a hidden name is never staged, so it is not
    # "recorded but missing". Every file the list names that is staged is still checked.
    dist = tmp_path / "staged" / "provisa-pyspark-dist"
    wheel = _wheel(dist, "provisa_pyspark-1.0-py3-none-any.whl")
    sums = tmp_path / "staged" / "provisa-pyspark-dist-sha256" / stage.SUMS
    sums.parent.mkdir(parents=True)
    sums.write_text(
        f"{hashlib.sha256(b'*').hexdigest()}  .gitignore\n"
        f"{hashlib.sha256(wheel.read_bytes()).hexdigest()}  {wheel.name}\n"
    )
    assert stage.collect(tmp_path / "staged", tmp_path / "out") == {
        wheel.name: hashlib.sha256(b"wheel").hexdigest()
    }
    wheel.write_bytes(b"changed")
    with pytest.raises(stage.StageError, match="has SHA-256"):
        stage.collect(tmp_path / "staged", tmp_path / "out2")
