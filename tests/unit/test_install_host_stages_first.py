# Copyright (c) 2026 Kenneth Stott
# Canary: 53e4da0c-43bf-4c01-9aa0-db8226f93b96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""scripts/install-host.sh stages the DuckDB extensions and connector bundles before the service starts.

Release 517's packaging run 48944610636: the service staged the bundles itself at its first start,
Maven Central answered HTTP 429 for 323 s, and the installer's 300 s health wait ended first, naming
a service that was not ready instead of the refused download. Here the repository is on localhost and
refuses for longer than the health wait. ``install_local`` runs with the host's own steps (Docker,
systemd, the wheels) stubbed; the stage command, its download and its backoff are the real ones, for
one connector bundle whose pinned SHA-256 is the served tarball's."""

# Requirements: REQ-2269, REQ-294, REQ-1989

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from provisa.runtime_deps import maven_bundles, pgwire_bundles

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parents[2]
_SCRIPT = _ROOT / "scripts" / "install-host.sh"
_HEALTH_WAIT = 2
_REFUSED_FOR = 4.0  # longer than the health wait


def _tar(entries: list[tuple[str, bytes]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _artifacts() -> dict[str, bytes]:
    """Maven filename -> tarball: one connector and the platform's shared store."""
    spec = pgwire_bundles.BundleSpec("file")
    version = spec.version.removeprefix("engine-v")
    variant = pgwire_bundles.bundle_variant()
    manifest = json.dumps([{"path": "jars/a.jar", "object": "jar0", "mode": 420}]).encode()
    return {
        f"{maven_bundles.SHARED_ARTIFACT}-{variant}-{version}.tar.gz": _tar(
            [("objects/jar0", b"jar")]
        ),
        f"{spec.artifact_name}-{variant}-{version}.tar.gz": _tar(
            [
                (f"{spec.asset_stem}/{maven_bundles.SHARED_MANIFEST}", manifest),
                (f"{spec.asset_stem}/bin/{spec.artifact_name}", b"#!/bin/sh\n"),
            ]
        ),
    }


class _Repository:
    """A Maven repository that answers 429 for ``refused_for`` seconds from its first request."""

    def __init__(self, refused_for: float, retry_after: str) -> None:
        self.files = _artifacts()
        self.statuses: list[int] = []
        first: list[float] = []
        repo = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                first.append(time.monotonic())
                body = b""
                if time.monotonic() - first[0] < refused_for:
                    self.send_response(429)
                    self.send_header("Retry-After", retry_after)
                    repo.statuses.append(429)
                else:
                    body = repo.files[self.path.rsplit("/", 1)[-1]]
                    self.send_response(200)
                    repo.statuses.append(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None: ...

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def repository(request) -> Iterator[_Repository]:
    repo = _Repository(*request.param)
    yield repo
    repo.close()


# The installed Python: the real stage command, its bundle step alone (the DuckDB extensions and the
# spaCy model come from a pip index), for the connector the repository serves.
_PYTHON = """
import json, os, subprocess, sys
sys.path.insert(0, {root!r})
from provisa.runtime_deps import pgwire_bundle_digests, pgwire_bundles, stage_assets, stage_pgwire_bundles

assert sys.argv[1:4] == ["-I", "-m", "provisa.runtime_deps.stage_assets"], sys.argv
pgwire_bundles.BUNDLE_CONNECTOR.clear()
pgwire_bundles.BUNDLE_CONNECTOR["files"] = "file"
pgwire_bundle_digests.BUNDLE_SHA256.update(json.loads({digests!r}))

def run(args, env):
    if args[-1].endswith("stage_pgwire_bundles"):
        os.environ.update(env)
        if stage_pgwire_bundles.main([]) != 0:
            raise subprocess.CalledProcessError(1, [sys.executable, *args])

every = stage_assets.stage
stage_assets.stage = lambda home: every(home, runner=run)
sys.exit(stage_assets.main(sys.argv[4:]))
"""

# The host: each step of install_local but the stage and the health check. The service does what
# `provisa run` does at its start: it stages what is not staged, then answers.
_HOST = r"""
preflight() { :; }
fetch_assets() { IH_SELECTED=wheel; }
mapfile() { cat >/dev/null; names=(wheel); }
ensure_user() { :; }
ensure_uv() { :; }
install_provisa() { :; }
install_trino_plugins() { :; }
load_zaychik_image() { :; }
write_files() { mkdir -p "$IH_DATA_DIR/native"; }
start_core() { :; }
start_trino() { :; }
start_zaychik() { :; }
prune_old_venvs() { :; }
runuser() { printf '%s\n' "$*" >> "$WORK/runuser"; shift 3; "$@"; }
docker() { case "$*" in *Health*) echo healthy ;; *) echo true ;; esac; }
service() {
  [ -x "$IH_DATA_DIR/native/runtime-deps/$LAUNCHER" ] ||
    "$IH_PREFIX/current/bin/python" -I -m provisa.runtime_deps.stage_assets "$IH_DATA_DIR/native" ||
    return 1
  touch "$WORK/ready"
}
systemctl() {
  case "$1" in restart) echo restart >> "$WORK/systemctl"; service > "$WORK/service.log" 2>&1 & ;; esac
}
curl() {
  local url="${*: -1}"
  case "$url" in
    */v1/info) echo '{"starting":false}' ;;
    */v1/query) echo '[{"user":"provisa"}]' ;;
    *) [ -f "$WORK/ready" ] && echo '{"status":"ready"} {"status":"ok"}' ;;
  esac
}
"""


def _install(tmp_path: Path, python: str, **env: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "python.py").write_text(python)
    installed = tmp_path / "prefix" / "current" / "bin" / "python"
    installed.parent.mkdir(parents=True)
    installed.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(tmp_path / "python.py"))} "$@"\n'
    )
    installed.chmod(0o755)
    spec = pgwire_bundles.BundleSpec("file")
    body = (
        f"source {shlex.quote(str(_SCRIPT))}\n"
        f"parse_args --version v0.1.0-alpha.517 --health-timeout {_HEALTH_WAIT} "
        f"--prefix {shlex.quote(str(tmp_path / 'prefix'))} "
        f"--data-dir {shlex.quote(str(tmp_path / 'data'))}\n"
        f"{_HOST}\ninstall_local"
    )
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", body],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "WORK": str(tmp_path),
            "LAUNCHER": f"{spec.version}/{spec.artifact_name}/bin/{spec.artifact_name}",
            **env,
        },
        capture_output=True,
        text=True,
    )


def _stage_command(repo: _Repository) -> str:
    digests = {name: hashlib.sha256(body).hexdigest() for name, body in repo.files.items()}
    return _PYTHON.format(root=str(_ROOT), digests=json.dumps(digests))


@pytest.mark.parametrize("repository", [(_REFUSED_FOR, "1")], indirect=True)
def test_a_repository_refusing_for_longer_than_the_health_wait_does_not_fail_the_install(
    tmp_path, repository
):
    done = _install(tmp_path, _stage_command(repository), PROVISA_MAVEN_REPOSITORY=repository.url)
    assert done.returncode == 0, done.stderr
    assert repository.statuses.count(429) > _HEALTH_WAIT
    assert "health check passed" in done.stderr
    # Its own named step, saying what it fetches and each wait the repository asked for.
    assert "staging the DuckDB extensions and connector bundles" in done.stderr
    assert "staging pgwire-file" in done.stdout
    assert "HTTP 429; retry 1 of 6 in 1s" in done.stderr
    # The service found everything staged.
    assert (tmp_path / "service.log").read_text() == ""


@pytest.mark.parametrize("repository", [(600.0, "0")], indirect=True)
def test_a_repository_that_keeps_refusing_fails_the_install_with_the_downloads_message(
    tmp_path, repository
):
    done = _install(tmp_path, _stage_command(repository), PROVISA_MAVEN_REPOSITORY=repository.url)
    assert done.returncode != 0
    shared = next(n for n in repository.files if n.startswith(maven_bundles.SHARED_ARTIFACT))
    assert f"FAIL: {repository.url}/" in done.stderr and f"/{shared}: HTTP 429" in done.stderr
    assert "ERROR: the DuckDB extensions and connector bundles did not stage" in done.stderr
    # The service was never started, so nothing is reported about its health.
    assert not (tmp_path / "systemctl").exists()
    assert "health check" not in done.stderr


def test_the_stage_runs_as_the_service_user_with_the_installers_package_sources(tmp_path):
    # The indexes, the repository, a proxy and a seed reach it from the installer's environment, and
    # ~ is the service user's; the GitHub token does not reach it.
    dump = (
        "import json, os, sys\nprint(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ)}))"
    )
    sources = {
        "PIP_INDEX_URL": "https://artifactory.example/pypi",
        "PROVISA_MAVEN_REPOSITORY": "https://artifactory.example/maven",
        "HTTPS_PROXY": "http://proxy.example:3128",
        "PROVISA_PGWIRE_BUNDLE_SEED": "/seed",
    }
    done = _install(tmp_path, dump, GITHUB_TOKEN="t0ken", **sources)
    ran = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("{")))
    data = tmp_path / "data"
    assert ran["argv"] == ["-I", "-m", "provisa.runtime_deps.stage_assets", str(data / "native")]
    assert sources.items() <= ran["env"].items()
    assert ran["env"]["HOME"] == str(data)
    assert "GITHUB_TOKEN" not in ran["env"]
    [call] = (tmp_path / "runuser").read_text().splitlines()
    assert call.startswith("-u provisa -- ")


def test_a_dry_runs_extension_wheels_reach_the_stage(tmp_path):
    dump = "import os\nprint('wheels=' + os.environ['PROVISA_DUCKDB_EXT_WHEELS'])"
    python = tmp_path / "prefix/current/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c {shlex.quote(dump)}\n")
    python.chmod(0o755)
    done = subprocess.run(
        [
            "bash",
            "-euo",
            "pipefail",
            "-c",
            f'source {shlex.quote(str(_SCRIPT))}\nrunuser() {{ shift 3; "$@"; }}\n'
            f"IH_PREFIX={shlex.quote(str(tmp_path / 'prefix'))} "
            f"IH_DATA_DIR={shlex.quote(str(tmp_path))} IH_DUCKDB_EXT_WHEELS_DIR=/srv/wheels\n"
            "stage_assets",
        ],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["wheels=/srv/wheels"]


def test_the_windows_launcher_waits_only_on_a_start_whose_assets_first_launch_staged():
    """provisa-native.ps1's 300 s /health wait never spans the download: first-launch-native.ps1
    stages in its own step, ends by name when that fails, and only then hands over to it; the start
    names the filled directories, and stages nothing itself."""
    first = (_ROOT / "packaging/windows/first-launch-native.ps1").read_text()
    staged = first.index("-I -m provisa.runtime_deps.stage_assets $ProvisaHome")
    refused = first.index("if ($LASTEXITCODE -ne 0)", staged)
    assert "did not stage" in first[refused : refused + 160] and "exit 1" in first[refused:]
    main = first[first.index("# -- Main --") :]
    assert main.index("\nStage-Runtime\n") < main.index("'provisa-native.ps1') restart")
    native = (_ROOT / "packaging/windows/provisa-native.ps1").read_text()
    assert "-m provisa.runtime_deps" not in native
    assert "$e['PROVISA_DUCKDB_EXT_DIR']" in native
    assert "$e['PROVISA_RUNTIME_DEPS_CACHE']" in native
