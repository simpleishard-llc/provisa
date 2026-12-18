# Copyright (c) 2026 Kenneth Stott
# Canary: 0c94f7e2-6d1b-4a83-b2c5-91e7d3f40a68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""REQ-294: every installer works the same: one stage command, assets from package repositories."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from provisa.runtime_deps import (
    maven_bundles,
    pgwire_bundle_digests,
    pgwire_bundles,
    stage_assets,
    stage_pgwire_bundles,
)
from provisa.runtime_deps.pgwire_bundles import BundleResolver, BundleSpec, BundleUnavailable

_REPO = Path(__file__).resolve().parents[2]
_LAUNCHERS = (
    "packaging/macos/first-launch.sh",
    "packaging/linux/first-launch.sh",
    "packaging/windows/first-launch-native.ps1",
)
_BUILDS = (
    "packaging/macos/build-dmg.sh",
    "packaging/linux/build-appimage.sh",
    "packaging/windows/build-sfx.ps1",
)


# ---- the stage command ---------------------------------------------------------------------------


def test_the_stage_command_stages_both_and_checks_the_extensions(tmp_path):
    ran: list[tuple[tuple[str, ...], dict]] = []
    stage_assets.stage(tmp_path, runner=lambda args, env: ran.append((args, dict(env))))
    assert [args[-1] for args, _ in ran] == [
        "provisa.federation.stage_duckdb_extensions",
        "provisa.federation.duckdb_extensions",
        "provisa.runtime_deps.stage_pgwire_bundles",
        "provisa.entities.text.stage_model",
    ]
    for _args, env in ran:
        assert env["PROVISA_DUCKDB_EXT_DIR"] == str(tmp_path / "duckdb-ext")
        assert env["PROVISA_RUNTIME_DEPS_CACHE"] == str(tmp_path / "runtime-deps")


def test_a_failed_step_fails_the_command_naming_it(monkeypatch, capsys, tmp_path):
    def fail(_home):
        args = ("-m", "provisa.federation.stage_duckdb_extensions")
        raise subprocess.CalledProcessError(1, [sys.executable, *args])

    monkeypatch.setattr(stage_assets, "stage", fail)
    assert stage_assets.main([str(tmp_path)]) == 1
    assert "stage_duckdb_extensions" in capsys.readouterr().err


def test_without_a_home_the_environment_names_the_directories(monkeypatch):
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", "/x")
    assert stage_assets.environment(None) == {}
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR")
    assert stage_assets.environment(None)["PROVISA_DUCKDB_EXT_DIR"].endswith(
        ".provisa/native/duckdb-ext"
    )


def test_every_connector_is_staged_govdata_included(tmp_path, monkeypatch):
    fetched: list[str] = []

    def downloader(spec: BundleSpec, dest: Path) -> None:
        fetched.append(spec.connector)
        (dest / "bin").mkdir(parents=True)
        (dest / "bin" / spec.artifact_name).write_text("#!/bin/sh\n")

    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    stage_pgwire_bundles.stage(tmp_path, downloader=downloader)
    assert "govdata" in fetched and len(fetched) == len(
        set(pgwire_bundles.BUNDLE_CONNECTOR.values())
    )
    assert (
        stage_pgwire_bundles.stage(tmp_path, downloader=downloader) == []
    )  # filled: nothing fetched


def _staged(root: Path, release: str, artifact: str) -> None:
    (root / release / artifact / "bin").mkdir(parents=True)
    (root / release / artifact / "bin" / artifact).write_text("#!/bin/sh\n")


def test_a_moved_pin_stages_at_the_new_release_the_bundles_staged_at_an_older_one(
    tmp_path, monkeypatch
):
    """The File Crawler listed no tables once the calcite pin moved to engine-v0.131.1: this
    machine had pgwire-file staged only at engine-v0.128.10. The moved bundles are the ones staged
    at another release and not at the pin; a connector never staged here is not fetched."""
    fetched: list[str] = []

    def downloader(spec: BundleSpec, dest: Path) -> None:
        fetched.append(spec.connector)
        (dest / "bin").mkdir(parents=True)
        (dest / "bin" / spec.artifact_name).write_text("#!/bin/sh\n")

    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    pinned = pgwire_bundles.RELEASE_TAG
    _staged(tmp_path, "engine-v0.128.10", "pgwire-file")
    _staged(tmp_path, "engine-v0.128.10", "pgwire-govdata")
    _staged(tmp_path, pinned, "pgwire-govdata")
    assert stage_pgwire_bundles.moved(tmp_path) == ["file"]
    stage_pgwire_bundles.stage(
        tmp_path, downloader=downloader, excepted=stage_pgwire_bundles._excepted(["file"])
    )
    assert fetched == ["file"]
    assert stage_pgwire_bundles.moved(tmp_path) == []


def test_moved_stages_nothing_on_a_machine_that_never_staged_a_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVISA_RUNTIME_DEPS_CACHE", str(tmp_path))
    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    assert stage_pgwire_bundles.moved(tmp_path) == []
    assert stage_pgwire_bundles.main(["--moved"]) == 0


def test_the_dev_launcher_stages_moved_bundles_before_each_backend_start():
    """start-ui-install.sh starts (and restarts) the backend through start_backend: the bundles
    whose pin moved are staged there first, and a failure to stage ends the start naming it."""
    text = (_REPO / "start-ui-install.sh").read_text()
    body = text[text.index("start_backend() {") : text.index("restart_backend() {")]
    stage = body.index("provisa.runtime_deps.stage_pgwire_bundles --moved")
    assert stage < body.index("serve_backend.py")


def test_only_names_a_real_connector(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("PROVISA_RUNTIME_DEPS_CACHE", str(tmp_path))
    assert stage_pgwire_bundles.main(["--only", "gomdata"]) == 1
    assert "gomdata" in capsys.readouterr().err


def test_nothing_the_server_runs_imports_a_staging_step():
    # The staging modules live in the package for an install to run; the server must not reach them.
    steps = {"stage_duckdb_extensions", "stage_pgwire_bundles", "stage_assets", "maven_bundles"}
    offenders: list[str] = []
    for path in sorted((_REPO / "provisa").rglob("*.py")):
        if "_ui" in path.parts or path.stem in steps or path.name == "cli.py":
            continue  # cli.py is first launch of a pip install, not the server
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(f"{node.module}.{a.name}" for a in node.names)]
            if any(n.rsplit(".", 1)[-1] in steps for n in names):
                offenders.append(f"{path.relative_to(_REPO)}:{node.lineno}")
    assert offenders == []


def test_a_refusal_names_the_stage_command():
    from provisa.core.engine_memory import STAGE_FIX

    assert "python -m provisa.runtime_deps.stage_assets" in STAGE_FIX
    assert "python -m provisa.runtime_deps.stage_assets" in pgwire_bundles.STAGE_FIX


# ---- the installers ------------------------------------------------------------------------------


@pytest.mark.parametrize("builder", _BUILDS)
def test_no_installer_carries_extensions_or_bundles(builder):
    text = (_REPO / builder).read_text()
    assert "installer_assets" not in text and "provisa-assets.tar.gz" not in text
    assert "stage_assets" not in text  # the installer stays small: staging is at first launch


@pytest.mark.parametrize("launcher", _LAUNCHERS)
def test_each_first_launch_runs_the_one_stage_command(launcher):
    text = (_REPO / launcher).read_text()
    assert "-I -m provisa.runtime_deps.stage_assets" in text
    assert "unpack" not in text.split("stage_assets")[0].rsplit("\n", 3)[-1]


def test_the_native_launchers_export_the_directories_the_command_fills():
    posix = (_REPO / "scripts/provisa").read_text()
    windows = (_REPO / "packaging/windows/provisa-native.ps1").read_text()
    assert f"PROVISA_DUCKDB_EXT_DIR=${{PROVISA_HOME}}/{stage_assets.DUCKDB_DIR}" in posix
    assert f"PROVISA_RUNTIME_DEPS_CACHE=${{PROVISA_HOME}}/{stage_assets.BUNDLES_DIR}" in posix
    assert f"'{stage_assets.DUCKDB_DIR}'" in windows and f"'{stage_assets.BUNDLES_DIR}'" in windows


@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.dev"])
def test_the_images_are_built_with_the_assets_inside_them(dockerfile):
    """provisa is /app in the final image, not site-packages: -I could not import it. Both images'
    RUN gives pip a find-links directory, the duckdb-ext-wheels stage, which a build's own run fills
    with the provisa-duckdb-ext wheels it built (empty, the Pages index is the only source), and
    the bundle stager a seed, the pgwire-bundles stage, which a CI build fills with the bundles its
    pgwire-bundles action primed (empty, the Maven repository is the only source)."""
    text = (_REPO / dockerfile).read_text()
    assert " python -m provisa.runtime_deps.stage_assets\n" in text
    assert "\nFROM scratch AS duckdb-ext-wheels\n" in text
    assert "\nFROM scratch AS pgwire-bundles\n" in text
    assert (
        "RUN --mount=type=bind,from=duckdb-ext-wheels,target=/duckdb-ext-wheels \\\n"
        "    --mount=type=bind,from=pgwire-bundles,target=/pgwire-bundles \\\n"
        "    PIP_FIND_LINKS=/duckdb-ext-wheels"
        f" {stage_pgwire_bundles.SEED_ENV}=/pgwire-bundles \\\n"
        "    python -m provisa.runtime_deps.stage_assets\n"
    ) in text
    assert text.count("provisa.runtime_deps.stage_assets") == 1
    assert "--except" not in text and "-I -m provisa.runtime_deps" not in text


def test_the_steps_inherit_isolation_from_the_command():
    # Only as isolated as the command: the image's provisa is on the working directory's path.
    assert ("-I" in stage_assets._PY) == bool(sys.flags.isolated)


def test_the_cloud_deploy_stages_every_bundle_before_recreating_the_stack():
    text = (_REPO / "scripts/deploy-cloud.sh").read_text()
    # push_overlay stages them, then asks for the recreate the arm's one restart does after it.
    overlay = text[text.index("\npush_overlay() {") :]
    overlay = overlay[: overlay.index("\n}\n")]
    stage = overlay.index("  stage_runtime_deps\n")
    assert stage < overlay.index("request_recreate check_overlay_mount")
    assert 'provisa.runtime_deps.stage_pgwire_bundles"' in text  # govdata too
    assert ":/root/.cache/provisa/runtime_deps" not in text


def test_the_ci_lanes_check_the_bundles_they_read():
    jobs = yaml.safe_load((_REPO / ".github/workflows/integration-suite-lanes.yml").read_text())[
        "jobs"
    ]
    for lane in ("salesforce", "servicenow", "microsoft_365", "google_workspace"):
        runs = [s.get("run") for s in jobs[lane]["steps"]]
        assert "uv run --no-sync python -m provisa.runtime_deps.pgwire_bundles" in runs, lane


def test_the_embedded_extra_holds_no_extension_wheels_and_pip():
    import tomllib

    extras = tomllib.loads((_REPO / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]
    embedded = extras["embedded"]
    assert "pip" in embedded
    assert not [d for d in embedded if "duckdb-extension" in d or "provisa-duckdb-ext" in d]


def test_there_is_one_extension_project():
    assert not (_REPO / "packaging" / "duckdb-ext-warehouse").exists()
    assert not (_REPO / "packaging" / "duckdb-ext-saas").exists()
    assert "provisa-duckdb-ext-" not in (_REPO / "packaging/duckdb-ext/pyproject.toml").read_text()


# ---- the Maven bundles ----------------------------------------------------------------------------


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        if rel.startswith("bin/"):
            path.chmod(0o755)
    return root


_JRE = b"J" * 8192
_CALCITE = b"C" * 8192


def _unpacked(tmp_path: Path) -> dict[str, Path]:
    return {
        "file": _tree(
            tmp_path / "file",
            {
                "jre/libjvm": _JRE,
                "lib/calcite.jar": _CALCITE,
                "bin/pgwire-file": b"#!" * 4096,
                "x": b"s",
            },
        ),
        "jira": _tree(
            tmp_path / "jira",
            {"jre/libjvm": _JRE, "lib/calcite.jar": _CALCITE, "bin/pgwire-jira": b"#?" * 4096},
        ),
    }


def _published(tmp_path: Path, version: str) -> Path:
    """The Maven layout of two connectors and the files they share, as the calcite engine release
    publishes it (REQ-294): each shared file once under ``objects/<sha256>-<mode>`` in
    ``pgwire-shared-<variant>``, and each connector's own files under ``<asset_stem>/`` with a
    manifest naming the shared files to link back in."""
    unpacked = _unpacked(tmp_path / "src")
    shared_paths = ("jre/libjvm", "lib/calcite.jar")
    repo = tmp_path / "repo" / "io" / "simpleishard"
    variant = pgwire_bundles.bundle_variant()

    def object_name(path: Path) -> str:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return f"{digest}-{path.stat().st_mode & 0o777:o}"

    def publish(artifact: str, built: Path) -> None:
        base = repo / artifact / version
        base.mkdir(parents=True)
        out = base / f"{artifact}-{version}.tar.gz"
        built.rename(out)

    shared = tmp_path / "shared.tar.gz"
    with tarfile.open(shared, "w:gz") as tar:
        for rel in shared_paths:
            source = unpacked["file"] / rel
            tar.add(source, arcname=f"objects/{object_name(source)}")
    publish(f"pgwire-shared-{variant}", shared)
    for connector, root in unpacked.items():
        stem = f"pgwire-{connector}-{version}-{variant}"
        entries = [{"path": rel, "object": object_name(root / rel)} for rel in shared_paths]
        built = tmp_path / f"{connector}.tar.gz"
        with tarfile.open(built, "w:gz") as tar:
            for path in sorted(root.rglob("*")):
                rel = path.relative_to(root).as_posix()
                if rel not in shared_paths:
                    tar.add(path, arcname=f"{stem}/{rel}", recursive=False)
            body = json.dumps(entries).encode()
            info = tarfile.TarInfo(f"{stem}/{maven_bundles.SHARED_MANIFEST}")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        publish(f"pgwire-{connector}-{variant}", built)
    return tmp_path / "repo"


def _serve(monkeypatch, repo: Path) -> None:
    """Serve ``repo`` as the Maven repository, each tarball in it pinned by its SHA-256 as
    ``bump_engine_release`` pins the published ones; the download checks the pin it is given."""
    for tarball in repo.rglob("*.tar.gz"):
        monkeypatch.setitem(
            pgwire_bundle_digests.BUNDLE_SHA256,
            tarball.name,
            hashlib.sha256(tarball.read_bytes()).hexdigest(),
        )

    def download(url: str, out: Path, expected: str) -> None:
        local = repo / url.removeprefix("https://maven.test/")
        if not local.is_file():
            raise BundleUnavailable(f"{url}: HTTP 404")
        body = local.read_bytes()
        assert hashlib.sha256(body).hexdigest() == expected, url
        out.write_bytes(body)

    monkeypatch.setenv(maven_bundles.REPOSITORY_ENV, "https://maven.test")
    monkeypatch.setattr(maven_bundles, "_download", download)


def test_a_bundle_fetched_from_maven_is_whole_and_shares_its_files_on_disk(tmp_path, monkeypatch):
    version = "0.1.0"
    _serve(monkeypatch, _published(tmp_path, version))
    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    cache = tmp_path / "cache"
    resolver = BundleResolver(cache_root=cache, downloader=maven_bundles.download_maven_bundle)
    for connector in ("file", "jira"):
        resolver.resolve(BundleSpec(connector, f"engine-v{version}"))
    first, second = (
        cache / f"engine-v{version}" / "pgwire-file",
        cache / f"engine-v{version}" / "pgwire-jira",
    )
    assert (first / "jre/libjvm").read_bytes() == _JRE
    assert (first / "bin/pgwire-file").stat().st_mode & 0o777 == 0o755
    assert not (first / maven_bundles.SHARED_MANIFEST).exists()
    assert (first / "jre/libjvm").stat().st_ino == (
        second / "jre/libjvm"
    ).stat().st_ino  # stored once


def test_a_bundle_absent_from_the_repository_fails_naming_it(tmp_path, monkeypatch):
    _serve(monkeypatch, tmp_path / "empty")
    for artifact in ("pgwire-shared-linux-x86_64", "pgwire-file-linux-x86_64"):
        monkeypatch.setitem(
            pgwire_bundle_digests.BUNDLE_SHA256,
            pgwire_bundles.maven_filename(artifact, "0.1.0"),
            "0" * 64,
        )
    with pytest.raises(BundleUnavailable, match="HTTP 404"):
        maven_bundles.download_maven_bundle(
            BundleSpec("file", "engine-v0.1.0", variant="linux-x86_64"),
            tmp_path / "out" / "pgwire-file",
        )
    assert list((tmp_path / "out").glob(".pgwire-file.*")) == []  # nothing left by halves


def test_a_manifest_escaping_the_bundle_is_refused(tmp_path):
    root = tmp_path / "bundle"
    root.mkdir()
    (root / maven_bundles.SHARED_MANIFEST).write_text(
        json.dumps([{"path": "../evil", "object": "x"}])
    )
    with pytest.raises(BundleUnavailable, match="unsafe"):
        maven_bundles._link_shared(root, tmp_path)


def _stream_fake(monkeypatch, bundle=None):
    """httpx.stream serving ``bundle`` for any URL and recording each URL asked for; any request
    when ``bundle`` is None fails the test."""
    import httpx

    requested = []

    class _Stream:
        def __init__(self, url):
            self.url = url
            self.encoding = "utf-8"
            self.headers = {}
            self.status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def iter_bytes(self):
            yield bundle

    def stream(_method, url, **_k):
        requested.append(url)
        assert bundle is not None, "nothing is downloaded that cannot be verified"
        return _Stream(url)

    monkeypatch.setattr(httpx, "stream", stream)
    return requested


def test_a_download_is_refused_when_it_does_not_match_its_pinned_sha256(tmp_path, monkeypatch):
    pinned = hashlib.sha256(b"what was published").hexdigest()
    arrived = hashlib.sha256(b"not what was published").hexdigest()
    requested = _stream_fake(monkeypatch, bundle=b"not what was published")
    with pytest.raises(BundleUnavailable, match="has SHA-256") as err:
        maven_bundles._download("https://m/x.tar.gz", tmp_path / "x", pinned)
    assert pinned in str(err.value) and arrived in str(err.value)
    assert requested == ["https://m/x.tar.gz"]  # no .sha256 (REQ-1989)
    assert not (tmp_path / "x").exists()


def test_a_tarball_with_no_pinned_sha256_is_refused_before_any_request(tmp_path, monkeypatch):
    requested = _stream_fake(monkeypatch)
    monkeypatch.setenv(maven_bundles.REPOSITORY_ENV, "https://m")
    with pytest.raises(BundleUnavailable, match="no SHA-256 is pinned for"):
        maven_bundles.download_maven_bundle(
            BundleSpec("file", "engine-v0.0.1", variant="linux-x86_64"),
            tmp_path / "out" / "pgwire-file",
        )
    assert requested == []


def test_a_bundle_without_its_launcher_is_refused_and_not_moved_into_place(tmp_path, monkeypatch):
    version = "0.1.0"
    repo = _published(tmp_path, version)
    variant = pgwire_bundles.bundle_variant()
    stem = f"pgwire-file-{version}-{variant}"
    tarball = (
        repo
        / "io"
        / "simpleishard"
        / f"pgwire-file-{variant}"
        / version
        / f"pgwire-file-{variant}-{version}.tar.gz"
    )
    with tarfile.open(tarball, "r:gz") as tar:
        kept = [(m, tar.extractfile(m).read() if m.isfile() else None) for m in tar.getmembers()]
    with tarfile.open(tarball, "w:gz") as tar:
        for member, body in kept:
            if member.name != f"{stem}/bin/pgwire-file":
                tar.addfile(member, io.BytesIO(body) if body is not None else None)
    _serve(monkeypatch, repo)
    out = tmp_path / "out" / "pgwire-file"
    with pytest.raises(BundleUnavailable, match="does not contain launcher"):
        maven_bundles.download_maven_bundle(BundleSpec("file", f"engine-v{version}"), out)
    assert not out.exists()
    assert list(out.parent.glob(".pgwire-file.*")) == []


def test_the_repository_is_the_machines(tmp_path, monkeypatch):
    settings = tmp_path / "settings.xml"
    settings.write_text(
        '<settings xmlns="http://maven.apache.org/SETTINGS/1.0.0"><mirrors><mirror>'
        "<id>corp</id><mirrorOf>central</mirrorOf><url>https://artifactory.corp/maven/</url>"
        "</mirror></mirrors></settings>"
    )
    monkeypatch.delenv(maven_bundles.REPOSITORY_ENV, raising=False)
    assert maven_bundles.repository(settings) == "https://artifactory.corp/maven"
    assert maven_bundles.repository(tmp_path / "absent.xml") == maven_bundles.CENTRAL
    monkeypatch.setenv(maven_bundles.REPOSITORY_ENV, "https://named/")
    assert maven_bundles.repository(settings) == "https://named"


def test_the_coordinates_are_per_connector_and_platform():
    assert maven_bundles.artifact_url("pgwire-file-macos-arm64", "0.1.0", "https://r") == (
        "https://r/io/simpleishard/pgwire-file-macos-arm64/0.1.0/pgwire-file-macos-arm64-0.1.0.tar.gz"
    )


# ---- a seed: bundles another job already staged (REQ-294, REQ-1989 amended 2026-11-24) -------------


def _runner_cache(tmp_path: Path, monkeypatch, connectors=("file", "jira")) -> Path:
    """A runtime-deps cache as a CI runner's pgwire-bundles action leaves it: staged from Maven
    (each tarball checked against its pinned SHA-256), connectors hard-linked into the shared store."""
    version = pgwire_bundles.RELEASE_TAG.removeprefix("engine-v")
    _serve(monkeypatch, _published(tmp_path / "published", version))
    cache = tmp_path / "runner-cache"
    resolver = BundleResolver(cache_root=cache, downloader=maven_bundles.download_maven_bundle)
    for connector in connectors:
        resolver.resolve(BundleSpec(connector))
    return cache


def _only(*connectors: str) -> list[str]:
    return stage_pgwire_bundles._excepted(list(connectors))


def _refuse(spec: BundleSpec, _dest: Path) -> None:
    raise AssertionError(f"{spec.artifact_name} was fetched though the seed holds it")


def test_a_seeded_bundle_is_staged_from_the_seed_and_nothing_is_fetched(tmp_path, monkeypatch):
    """The image build mounts the bundles the run's pgwire-bundles action primed (Docker Image run
    48075348789 fetched all 18 from repo1.maven.org inside the build and was refused with 429)."""
    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    seed = _runner_cache(tmp_path, monkeypatch)
    image = tmp_path / "image-cache"
    staged = stage_pgwire_bundles.stage(
        image, downloader=_refuse, excepted=_only("file", "jira"), seed=seed
    )
    assert staged == ["pgwire-file", "pgwire-jira"]
    release = image / pgwire_bundles.RELEASE_TAG
    first, second = release / "pgwire-file", release / "pgwire-jira"
    assert (first / "jre/libjvm").read_bytes() == _JRE
    assert (first / "bin/pgwire-file").stat().st_mode & 0o777 == 0o755
    # Each shared file is still held once: the seed's hard links are kept, not copied apart.
    assert (first / "jre/libjvm").stat().st_ino == (second / "jre/libjvm").stat().st_ino
    store = release / f".shared-{pgwire_bundles.bundle_variant()}"
    assert (first / "jre/libjvm").stat().st_ino in {p.stat().st_ino for p in store.rglob("*")}
    # And not the seed's own files: the image's copy is its own.
    assert (first / "jre/libjvm").stat().st_ino != (
        seed / pgwire_bundles.RELEASE_TAG / "pgwire-file" / "jre/libjvm"
    ).stat().st_ino
    pgwire_bundles.verify_staged(image, excepted=_only("file", "jira"))


def test_a_bundle_the_seed_does_not_hold_is_fetched(tmp_path, monkeypatch):
    """A seed that lacks a bundle (no context given: the Dockerfile's empty stage) leaves it to the
    repository, as REQ-294 stages any directory not already filled."""
    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    seed = _runner_cache(tmp_path, monkeypatch, connectors=("file",))
    fetched: list[str] = []

    def downloader(spec: BundleSpec, dest: Path) -> None:
        fetched.append(spec.connector)
        maven_bundles.download_maven_bundle(spec, dest)

    image = tmp_path / "image-cache"
    stage_pgwire_bundles.stage(
        image, downloader=downloader, excepted=_only("file", "jira"), seed=seed
    )
    assert fetched == ["jira"]
    empty = tmp_path / "empty-seed"
    empty.mkdir()
    fetched.clear()
    stage_pgwire_bundles.stage(
        tmp_path / "plain", downloader=downloader, excepted=_only("file"), seed=empty
    )
    assert fetched == ["file"]


def test_a_seed_staged_for_another_platform_is_refused(tmp_path, monkeypatch):
    """A bundle's directory does not name its platform: only the seed's shared store does. An
    arm64 image given an x86_64 runner's bundles would run binaries it cannot execute."""
    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    seed = _runner_cache(tmp_path, monkeypatch, connectors=("file",))
    release = seed / pgwire_bundles.RELEASE_TAG
    (release / f".shared-{pgwire_bundles.bundle_variant()}").rename(release / ".shared-other-os")
    with pytest.raises(BundleUnavailable, match="another platform"):
        stage_pgwire_bundles.stage(
            tmp_path / "image-cache", downloader=_refuse, excepted=_only("file"), seed=seed
        )


def test_the_command_takes_its_seed_from_the_environment(tmp_path, monkeypatch):
    seen: list[Path | None] = []
    monkeypatch.setenv("PROVISA_RUNTIME_DEPS_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(
        stage_pgwire_bundles, "stage", lambda _root, *, excepted, seed: seen.append(seed) or []
    )
    monkeypatch.setattr(stage_pgwire_bundles, "verify_staged", lambda _root, excepted: None)
    monkeypatch.delenv(stage_pgwire_bundles.SEED_ENV, raising=False)
    assert stage_pgwire_bundles.main([]) == 0
    monkeypatch.setenv(stage_pgwire_bundles.SEED_ENV, str(tmp_path / "seed"))
    assert stage_pgwire_bundles.main([]) == 0
    assert seen == [None, tmp_path / "seed"]
