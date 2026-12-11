# Copyright (c) 2026 Kenneth Stott
# Canary: 6b79bb8c-a54d-478d-81d7-05f000937886
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pinned python-build-standalone CPython comes from PyPI, as provisa-python-runtime
(maintainer 2026-12-01: runtime assets from the registries). An image's Python is fetched with
``pip download --require-hashes`` from the configured index, the wheel's own pinned sum and then the
archive's are checked, and the release builds each wheel reproducibly to exactly the pinned sum.
No network: the wheels are built here from stand-in archives and the fetchers are stand-ins."""

# Requirements: REQ-2098
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from provisa.runtime_deps import code_runtimes, python_runtime_wheels
from provisa.runtime_deps.code_runtimes import (
    LINUX_ARM64,
    PYPI_WHEEL,
    Asset,
    CodeRuntimeResolver,
    RuntimePin,
    RuntimeUnavailable,
)
from provisa.runtime_deps.python_runtime_wheels import RuntimeWheel

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
_BUILDER = REPO / "packaging" / "python-runtime" / "build_wheels.py"


def _builder():
    spec = importlib.util.spec_from_file_location("python_runtime_build_wheels", _BUILDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tgz(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return buf.getvalue()


_ARCHIVE = _tgz({"python/bin/python3.12": b"#!/bin/sh\necho python\n"})


def _stand_in(archive: bytes = _ARCHIVE) -> tuple[RuntimeWheel, bytes]:
    """A wheel pinned like the real one, of a stand-in archive, built by the release's builder."""
    builder = _builder()
    pins = builder.load_pins()
    wheel = replace(
        python_runtime_wheels.WHEELS[LINUX_ARM64],
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        wheel_sha256="0" * 64,
    )
    data = builder.wheel_bytes(pins, wheel, archive)
    return replace(wheel, wheel_sha256=hashlib.sha256(data).hexdigest()), data


def _pin(monkeypatch, wheel: RuntimeWheel) -> None:
    asset = Asset(wheel.archive, wheel.archive_sha256, "python/bin/python3.12", wheel=wheel)
    pin = RuntimePin("python", python_runtime_wheels.VERSION, PYPI_WHEEL, {LINUX_ARM64: asset})
    monkeypatch.setitem(code_runtimes.RUNTIMES, "python", pin)


def _no_url(url: str) -> bytes:
    raise AssertionError(f"fetched {url}")


def test_the_pinned_python_is_a_pypi_wheel_for_every_platform_and_names_no_url():
    pin = code_runtimes.RUNTIMES["python"]
    assert pin.url_template == PYPI_WHEEL
    assert pin.version == "3.12.14+20260924"
    tags = {}
    for key, asset in pin.assets.items():
        wheel = asset.wheel
        assert wheel is python_runtime_wheels.WHEELS[key]
        assert asset.filename == wheel.archive and asset.digest == wheel.archive_sha256
        assert wheel.filename == (
            f"provisa_python_runtime-3.12.14.20260924-py3-none-{wheel.platform_tag}.whl"
        )
        assert wheel.requirement == (
            f"provisa-python-runtime==3.12.14.20260924 --hash=sha256:{wheel.wheel_sha256}"
        )
        assert len(wheel.wheel_sha256) == 64 and int(wheel.wheel_sha256, 16) >= 0
        assert "://" not in pin.url(asset)
        tags[key] = wheel.platform_tag
    assert tags == {
        code_runtimes.DARWIN_ARM64: "macosx_11_0_arm64",
        code_runtimes.LINUX_X64: "manylinux_2_17_x86_64",
        LINUX_ARM64: "manylinux_2_17_aarch64",
        code_runtimes.WINDOWS_X64: "win_amd64",
    }


def test_an_images_python_is_taken_out_of_its_wheel_checked_and_extracted(tmp_path, monkeypatch):
    wheel, data = _stand_in()
    _pin(monkeypatch, wheel)
    asked: list[RuntimeWheel] = []

    def fetch(pinned: RuntimeWheel) -> bytes:
        asked.append(pinned)
        return data

    resolver = CodeRuntimeResolver(
        cache_root=tmp_path, fetcher=_no_url, wheel_fetcher=fetch, host=LINUX_ARM64
    )
    exe = resolver.resolve("python")
    assert exe.read_bytes() == b"#!/bin/sh\necho python\n"
    assert asked == [wheel]
    # The image layer is written from the archive itself, cached unextracted.
    asset, archive = resolver.archive("python")
    assert archive == _ARCHIVE and asset.wheel == wheel
    assert resolver.resolve("python") == exe and len(asked) == 2  # archive() fetched once more
    resolver.archive("python")
    assert len(asked) == 2  # a cached archive is never fetched again


def test_a_wheel_whose_sum_is_not_the_pinned_one_is_refused_before_anything_is_extracted(
    tmp_path, monkeypatch
):
    wheel, data = _stand_in()
    _pin(monkeypatch, replace(wheel, wheel_sha256="f" * 64))
    resolver = CodeRuntimeResolver(
        cache_root=tmp_path, fetcher=_no_url, wheel_fetcher=lambda _: data, host=LINUX_ARM64
    )
    with pytest.raises(RuntimeUnavailable, match="not the pinned " + "f" * 64):
        resolver.resolve("python")
    assert not list(tmp_path.rglob("python3.12"))


def test_an_archive_in_the_wheel_whose_sum_is_not_the_pinned_one_is_refused(tmp_path, monkeypatch):
    wheel, data = _stand_in()
    _pin(monkeypatch, replace(wheel, archive_sha256="e" * 64))
    resolver = CodeRuntimeResolver(
        cache_root=tmp_path, fetcher=_no_url, wheel_fetcher=lambda _: data, host=LINUX_ARM64
    )
    with pytest.raises(RuntimeUnavailable, match="not the pinned " + "e" * 64):
        resolver.resolve("python")
    assert not list(tmp_path.rglob("python3.12"))


def test_the_wheel_is_fetched_by_pip_hash_checked_from_the_configured_index(monkeypatch):
    """pip download, the wheel's platform, --require-hashes with the pinned sum, and no index
    named: pip's own configuration (pip.conf, PIP_INDEX_URL) chooses it."""
    wheel, data = _stand_in()
    ran: dict = {}

    def run(command, check, stdout):
        assert check is True
        assert stdout is sys.stderr
        ran["command"] = command
        requirements = Path(command[command.index("-r") + 1])
        ran["requirements"] = requirements.read_text(encoding="utf-8")
        dest = Path(command[command.index("--dest") + 1])
        dest.mkdir(parents=True)
        (dest / wheel.filename).write_bytes(data)

    monkeypatch.setattr(subprocess, "run", run)
    assert code_runtimes.pip_download_wheel(wheel) == data
    command = ran["command"]
    assert command[:4] == [sys.executable, "-m", "pip", "download"]
    for flag in ("--no-deps", "--only-binary=:all:", "--require-hashes"):
        assert flag in command
    assert command[command.index("--platform") + 1] == "manylinux_2_17_aarch64"
    assert not any("index" in part or "find-links" in part for part in command)
    assert ran["requirements"] == wheel.requirement + "\n"


def test_a_pip_failure_is_refused_by_name(monkeypatch):
    wheel, _ = _stand_in()

    def run(command, check, stdout):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeUnavailable, match="pip could not fetch provisa-python-runtime"):
        code_runtimes.pip_download_wheel(wheel)


# -- the release's build ------------------------------------------------------------------------


def test_the_wheel_is_built_reproducibly_and_holds_the_archive_unchanged():
    builder = _builder()
    pins = builder.load_pins()
    wheel = pins.WHEELS[("Linux", "aarch64")]
    first = builder.wheel_bytes(pins, wheel, _ARCHIVE)
    assert builder.wheel_bytes(pins, wheel, _ARCHIVE) == first
    with zipfile.ZipFile(io.BytesIO(first)) as built:
        names = built.namelist()
        assert built.read(wheel.member) == _ARCHIVE
        assert all(info.compress_type == zipfile.ZIP_STORED for info in built.infolist())
        assert {info.date_time for info in built.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        dist_info = "provisa_python_runtime-3.12.14.20260924.dist-info"
        tag = built.read(f"{dist_info}/WHEEL").decode()
        assert "Tag: py3-none-manylinux_2_17_aarch64\n" in tag
        metadata = built.read(f"{dist_info}/METADATA").decode()
        assert "Name: provisa-python-runtime\n" in metadata
        assert "Version: 3.12.14.20260924\n" in metadata
        record = built.read(f"{dist_info}/RECORD").decode().splitlines()
    assert names[-1] == f"{dist_info}/RECORD"
    assert sorted(line.split(",")[0] for line in record) == sorted(names)


def test_the_builder_and_the_runtime_read_the_same_pins():
    pins = _builder().load_pins()
    assert {
        key: (w.triple, w.platform_tag, w.archive_sha256, w.wheel_sha256)
        for key, w in pins.WHEELS.items()
    } == {
        key: (w.triple, w.platform_tag, w.archive_sha256, w.wheel_sha256)
        for key, w in python_runtime_wheels.WHEELS.items()
    }


def test_the_build_refuses_a_wheel_whose_sum_is_not_the_pinned_one(tmp_path, monkeypatch, capsys):
    """Only the pinned bytes go to PyPI: the build writes no wheel whose sum differs."""
    builder = _builder()
    pins = builder.load_pins()
    for wheel in pins.WHEELS.values():
        (tmp_path / wheel.archive).write_bytes(_ARCHIVE)
    stand_in = {
        key: replace(w, archive_sha256=hashlib.sha256(_ARCHIVE).hexdigest())
        for key, w in pins.WHEELS.items()
    }
    monkeypatch.setattr(builder, "load_pins", lambda: _with(pins, stand_in))
    assert builder.build(tmp_path / "dist", tmp_path) == 1
    assert not list((tmp_path / "dist").glob("*.whl"))
    assert "not the pinned" in capsys.readouterr().err


def test_the_build_refuses_an_archive_whose_sum_is_not_the_pinned_one(tmp_path):
    builder = _builder()
    for wheel in builder.load_pins().WHEELS.values():
        (tmp_path / wheel.archive).write_bytes(_ARCHIVE)
    with pytest.raises(SystemExit, match="not the pinned"):
        builder.build(tmp_path / "dist", tmp_path)


def test_extract_gives_the_installer_the_checked_archive(tmp_path, monkeypatch):
    """build-sfx.ps1 takes the Windows archive out of the wheel the run built, both sums checked."""
    builder = _builder()
    pins = builder.load_pins()
    archive_sum = hashlib.sha256(_ARCHIVE).hexdigest()
    windows = replace(pins.WHEELS[("Windows", "AMD64")], archive_sha256=archive_sum)
    data = builder.wheel_bytes(pins, windows, _ARCHIVE)
    windows = replace(windows, wheel_sha256=hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(builder, "load_pins", lambda: _with(pins, {("Windows", "AMD64"): windows}))
    (tmp_path / windows.filename).write_bytes(data)
    assert builder.extract(tmp_path, "win_amd64", tmp_path / "out") == 0
    assert (tmp_path / "out" / windows.archive).read_bytes() == _ARCHIVE
    (tmp_path / windows.filename).write_bytes(data + b"x")
    with pytest.raises(pins.WheelRefused, match="not the pinned"):
        builder.extract(tmp_path, "win_amd64", tmp_path / "out")


def _with(pins, wheels):
    """The pins module with its WHEELS replaced."""
    return SimpleNamespace(**{**vars(pins), "WHEELS": wheels})


def test_the_windows_installer_takes_the_runs_wheel_never_a_github_release():
    script = (REPO / "packaging" / "windows" / "build-sfx.ps1").read_text(encoding="utf-8")
    assert "github.com" not in script and "Invoke-WebRequest" not in script
    assert "packaging\\python-runtime\\build_wheels.py" in script
    assert "extract" in script and "win_amd64" in script


def _connector_leg() -> dict:
    """The release's first leg (release-platform-connectors.yml): it builds the runtime wheels,
    because its connector block's image is the first thing of the release that needs them."""
    workflows = REPO / ".github" / "workflows"
    return yaml.safe_load((workflows / "release-platform-connectors.yml").read_text())["jobs"]


def test_the_release_builds_the_wheels_hands_windows_its_own_and_uploads_them_to_pypi():
    workflows = REPO / ".github" / "workflows"
    steps = _connector_leg()["package-python-runtime"]["steps"]
    assert any(
        "packaging/python-runtime/build_wheels.py build dist-python-runtime" in str(s.get("run"))
        for s in steps
    )
    [upload] = [s for s in steps if s.get("uses") == "actions/upload-artifact@v4"]
    assert upload["with"]["name"] == "provisa-python-runtime-wheels"
    assert upload["with"]["if-no-files-found"] == "error"
    windows = yaml.safe_load((workflows / "release-windows.yml").read_text())["jobs"]
    steps = windows["build-windows-core"]["steps"]
    names = [s.get("with", {}).get("name") for s in steps]
    build = next(i for i, s in enumerate(steps) if "build-sfx.ps1" in str(s.get("run")))
    taken = names.index("provisa-python-runtime-wheels")
    assert taken < build
    assert steps[taken]["with"]["path"] == "packaging/python-runtime/dist/"


def test_a_tagged_publish_uploads_the_wheels_the_connector_leg_built():
    """The publish job downloads exactly the artifact the build job uploads, waits for the leg that
    builds it, runs on the tagged publish (and only then), and holds the environment PyPI's pending
    publisher is registered for (`pypi-python-runtime`)."""
    workflows = REPO / ".github" / "workflows"
    release = yaml.safe_load((workflows / "build-dmg.yml").read_text())["jobs"]
    build = _connector_leg()["package-python-runtime"]
    assert "if" not in build, "the wheels are built on every run, dry run or publish"
    [upload] = [s for s in build["steps"] if s.get("uses") == "actions/upload-artifact@v4"]
    built = upload["with"]["name"]
    leg = next(
        n
        for n, j in release.items()
        if j.get("uses") == "./.github/workflows/release-platform-connectors.yml"
    )
    # Built once per run: no other leg builds them.
    for path in sorted(workflows.glob("*.yml")):
        if path.name != "release-platform-connectors.yml":
            assert "build_wheels.py build dist-python-runtime" not in path.read_text(), path.name

    publish = release["publish-python-runtime-pypi"]
    assert leg in publish["needs"]
    assert publish["if"] == release["publish-pypi"]["if"]
    assert "github.ref_type == 'tag'" in publish["if"] and "inputs.publish == true" in publish["if"]
    assert publish["environment"] == "pypi-python-runtime"
    # REQ-1989 (amended 2026-12-08, PUBLISH ONLY WHAT PASSED): uploaded only once the full set and
    # the install tests passed on those files; contents: read for the checkout of the pin check.
    assert "needs.full-set.result == 'success'" in publish["if"]
    assert "needs.install-host.result == 'success'" in publish["if"]
    # actions: read -- a release that publishes an earlier run's builds (publish_from_run).
    assert publish["permissions"] == {"contents": "read", "id-token": "write", "actions": "read"}
    [download] = [s for s in publish["steps"] if s.get("uses") == "actions/download-artifact@v4"]
    assert download["with"]["name"] == built
    [upload_pypi] = [s for s in publish["steps"] if "gh-action-pypi-publish" in str(s.get("uses"))]
    assert upload_pypi["with"]["packages-dir"] == download["with"]["path"]
    # Each wheel is checked against its pinned SHA-256 between the download and the upload.
    [check] = [s for s in publish["steps"] if "build_wheels.py index" in str(s.get("run"))]
    order = publish["steps"]
    assert order.index(download) < order.index(check) < order.index(upload_pypi)
    assert check["run"].split()[3] == download["with"]["path"].rstrip("/")
    # The release's final job waits for this upload.
    assert "publish-python-runtime-pypi" in release["publish"]["needs"]
    # And no other PyPI job uploads it: one project, one environment.
    for name in ("publish-pypi", "publish-provisa-pypi", "publish-spacy-model-pypi"):
        assert built not in str(release[name]["steps"])


def test_the_wheels_the_build_writes_are_the_version_the_runtime_asks_pip_for():
    """build_wheels.py writes each wheel under the filename the resolver's requirement names: the
    pin `3.12.14.20260924` is one module's, read by both."""
    builder = _builder()
    pins = builder.load_pins()
    assert pins.WHEEL_VERSION == python_runtime_wheels.WHEEL_VERSION
    for key, wheel in python_runtime_wheels.WHEELS.items():
        asset = code_runtimes.RUNTIMES["python"].assets[key]
        assert asset.wheel is wheel
        assert wheel.filename.startswith(f"provisa_python_runtime-{pins.WHEEL_VERSION}-py3-none-")
        assert wheel.requirement.startswith(f"provisa-python-runtime=={pins.WHEEL_VERSION} ")


def test_ci_lanes_stage_this_commits_wheels_and_never_ask_pypi():
    """A pin moves on main before a release publishes it, so a CI lane takes the wheels the
    release's own builder makes from this commit's pins, through pip's find-links; the hash check
    still decides. The integration suite's lanes (the code-source remote-host tests) turn it on."""
    action = yaml.safe_load(
        (REPO / ".github" / "actions" / "python-runtime-wheels" / "action.yml").read_text()
    )
    steps = action["runs"]["steps"]
    text = str(steps)
    assert "packaging/python-runtime/build_wheels.py build" in text
    assert "PIP_FIND_LINKS=" in text
    assert "pip install" not in text and "pip download" not in text and "pypi.org" not in text
    [restore] = [s for s in steps if s.get("uses") == "actions/cache/restore@v4"]
    key = restore["with"]["key"]
    assert "provisa/runtime_deps/python_runtime_wheels.py" in key
    assert "packaging/python-runtime/build_wheels.py" in key

    workflows = REPO / ".github" / "workflows"
    lane = yaml.safe_load((workflows / "lane.yml").read_text())
    trigger = lane.get("on", lane.get(True))
    assert trigger["workflow_call"]["inputs"]["python-runtime-wheels"]["type"] == "boolean"
    [job] = lane["jobs"].values()
    [stage] = [
        s for s in job["steps"] if s.get("uses") == "./.github/actions/python-runtime-wheels"
    ]
    assert stage["if"] == "inputs.python-runtime-wheels"
    suite = yaml.safe_load((workflows / "integration-suite-lanes.yml").read_text())["jobs"]["suite"]
    assert suite["with"]["python-runtime-wheels"] is True


# -- the release's connector block: this run's wheels, from a local index ------------------------


def _indexed(tmp_path, monkeypatch) -> tuple[RuntimeWheel, bytes, Path, object]:
    """A stand-in wheel pinned in the builder's pins, its file in a run's artifact directory."""
    builder = _builder()
    pins = builder.load_pins()
    wheel, data = _stand_in()
    monkeypatch.setattr(builder, "load_pins", lambda: _with(pins, {LINUX_ARM64: wheel}))
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    (artifact / wheel.filename).write_bytes(data)
    return wheel, data, artifact, builder


def test_the_runs_wheels_are_served_to_pip_from_a_local_index(tmp_path, monkeypatch):
    """REQ-1989 (amended 2026-12-08): the release installs the files its own run built, from a
    local pip index named by PIP_INDEX_URL, never from PyPI. A real ``pip download`` (offline) of
    the hash-pinned requirement finds the run's wheel in the index ``index`` writes."""
    wheel, data, artifact, builder = _indexed(tmp_path, monkeypatch)
    index = tmp_path / "index"
    assert builder.index(artifact, index) == 0
    for name in ("PIP_FIND_LINKS", "PIP_EXTRA_INDEX_URL", "PIP_NO_INDEX"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    monkeypatch.setenv("PIP_INDEX_URL", index.as_uri())
    assert code_runtimes.pip_download_wheel(wheel) == data


def test_pips_progress_stays_off_stdout(tmp_path, monkeypatch, capfd):
    """REQ-2225: ``provisa connector build`` prints its block on stdout and the release parses that
    as YAML; release 518's block step failed on pip's own lines in it ("Looking in indexes",
    "Processing ...", "Saved ..."). A real ``pip download`` keeps stdout empty and says all of
    that on stderr."""
    wheel, data, artifact, builder = _indexed(tmp_path, monkeypatch)
    index = tmp_path / "index"
    assert builder.index(artifact, index) == 0
    for name in ("PIP_FIND_LINKS", "PIP_EXTRA_INDEX_URL", "PIP_NO_INDEX", "PIP_QUIET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    monkeypatch.setenv("PIP_INDEX_URL", index.as_uri())
    capfd.readouterr()
    assert code_runtimes.pip_download_wheel(wheel) == data
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "Saved " in captured.err


def test_the_index_refuses_a_wheel_whose_sum_is_not_the_pinned_one(tmp_path, monkeypatch):
    wheel, data, artifact, builder = _indexed(tmp_path, monkeypatch)
    (artifact / wheel.filename).write_bytes(data + b"x")
    with pytest.raises(SystemExit, match="not the pinned"):
        builder.index(artifact, tmp_path / "index")
    assert not (tmp_path / "index").exists()


def test_the_index_refuses_a_missing_wheel_and_a_file_it_does_not_pin(tmp_path, monkeypatch):
    wheel, data, artifact, builder = _indexed(tmp_path, monkeypatch)
    (artifact / "stray.whl").write_bytes(b"x")
    with pytest.raises(SystemExit, match="stray.whl"):
        builder.index(artifact, tmp_path / "index")
    (artifact / "stray.whl").unlink()
    (artifact / wheel.filename).unlink()
    with pytest.raises(SystemExit, match=wheel.filename):
        builder.index(artifact, tmp_path / "index")


def test_the_connector_block_takes_the_runtime_from_this_runs_wheels_never_pypi():
    """Run 48210249720: the block's image build asked PyPI for provisa-python-runtime, which this
    same release publishes only after every leg passed. The block's job waits for the job that
    builds the wheels, downloads that artifact, checks it into a local index, and names only that
    index to pip (PIP_INDEX_URL) for the image build."""
    leg = _connector_leg()
    build = leg["package-python-runtime"]
    [upload] = [s for s in build["steps"] if s.get("uses") == "actions/upload-artifact@v4"]
    block = leg["platform-connectors"]
    assert block["needs"] == "package-python-runtime"
    steps = block["steps"]
    [download] = [i for i, s in enumerate(steps) if s.get("uses") == "actions/download-artifact@v4"]
    assert steps[download]["with"]["name"] == upload["with"]["name"]
    # Staged on a dry run too: a dry run proves the artifact and its sums before a release needs them.
    assert "if" not in steps[download]
    wheels = steps[download]["with"]["path"]
    [index] = [i for i, s in enumerate(steps) if "build_wheels.py index" in str(s.get("run"))]
    assert "if" not in steps[index]
    assert wheels in steps[index]["run"]
    [connector] = [i for i, s in enumerate(steps) if "provisa connector build" in str(s.get("run"))]
    # REQ-1989: built on a dry run too, exactly as on a release (518's tag build 48242331380).
    assert "if" not in steps[connector]
    assert download < index < connector
    env = steps[connector]["env"]
    # `build_wheels.py index <wheels> <served>`: the paths are the runner's temp directory's.
    *_, served = re.findall(r"\$\{\{ runner\.temp \}\}/\S+", steps[index]["run"])
    assert env["PIP_INDEX_URL"] == f"file://{served}"
    for name in ("PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS"):
        assert name not in env
    assert "pypi.org" not in str(block)
