# Copyright (c) 2026 Kenneth Stott
# Canary: f6e1ff9a-b5f4-452b-a79c-1a4c6bdf1dca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The shell installers download a GitHub release asset through the REST API, never from its
github.com release-download address (HTTP 618 jwt:expired: github.com's edge caches the 302 to a
signed URL whose jwt has expired). The three scripts each carry the same
``download_release_asset``; it is run here as they run it, under ``bash -euo pipefail``, against a
stub of the release API."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.unit.shell_release_double import CURL_STUB, serve_release

_ROOT = Path(__file__).parents[2]
_SCRIPTS = [
    _ROOT / "packaging/linux/first-launch.sh",
    _ROOT / "packaging/macos/first-launch.sh",
    _ROOT / "scripts/install-host.sh",
]
_REPO = "simpleishard-llc/provisa"
_TAG = "v0.1.0-alpha.514"
_ASSETS = {f"asset-{n}.tar.gz": f"bytes of {n}".encode() for n in range(5)}
_FUNCTIONS = ["_github_api_curl", "download_release_asset"]


def _function(script: Path, name: str) -> str:
    text = script.read_text()
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _run(
    script: Path, tmp_path: Path, name: str, token: str | None = None
) -> subprocess.CompletedProcess[str]:
    body = "\n".join(
        [
            CURL_STUB.replace("curl()", "_stub_curl()", 1),
            'curl() { printf "%s\\n" "$*" >> "$ARGS"; _stub_curl "$@"; }',
            *(_function(script, f) for f in _FUNCTIONS),
            f'download_release_asset {_REPO} {_TAG} "{name}" "{tmp_path}/out"',
        ]
    )
    env = {
        "PATH": os.environ["PATH"],
        "API_DIR": str(tmp_path / "api"),
        "FETCHED": str(tmp_path / "fetched"),
        "ARGS": str(tmp_path / "args"),
    }
    if token is not None:
        env["GITHUB_TOKEN"] = token
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", body], env=env, capture_output=True, text=True
    )


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_an_asset_on_a_later_page_of_the_listing_is_downloaded_by_its_api_address(script, tmp_path):
    serve_release(tmp_path / "api", _REPO, _TAG, _ASSETS, page_size=2)
    done = _run(script, tmp_path, "asset-4.tar.gz")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out").read_bytes() == b"bytes of 4"
    assert (tmp_path / "fetched").read_text().splitlines() == [
        f"release {_REPO} {_TAG}",
        "asset asset-4.tar.gz",
    ]


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_an_asset_named_like_the_release_is_its_own_asset(script, tmp_path):
    # The release's own "name" is the first asset's: only a name inside an asset counts.
    serve_release(tmp_path / "api", _REPO, _TAG, _ASSETS, page_size=100)
    done = _run(script, tmp_path, "asset-0.tar.gz")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out").read_bytes() == b"bytes of 0"


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_an_asset_the_release_does_not_list_is_named_and_refused(script, tmp_path):
    serve_release(tmp_path / "api", _REPO, _TAG, _ASSETS)
    done = _run(script, tmp_path, "nope.tar.gz")
    assert done.returncode == 1
    assert f"release {_TAG} of {_REPO} has no asset nope.tar.gz" in done.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_a_release_that_does_not_exist_is_refused(script, tmp_path):
    (tmp_path / "api").mkdir()
    done = _run(script, tmp_path, "asset-1.tar.gz")
    assert done.returncode == 1
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_the_token_authenticates_the_api_requests_when_set_and_is_never_invented(script, tmp_path):
    serve_release(tmp_path / "api", _REPO, _TAG, _ASSETS)
    done = _run(script, tmp_path, "asset-1.tar.gz")
    assert done.returncode == 0, done.stderr
    assert "Authorization" not in (tmp_path / "args").read_text()
    (tmp_path / "args").unlink()
    done = _run(script, tmp_path, "asset-1.tar.gz", token="t0ken")
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "args").read_text().splitlines()
    assert len(calls) == 3 and all("Authorization: Bearer t0ken" in call for call in calls)


def test_the_three_scripts_carry_the_same_download():
    for name in _FUNCTIONS:
        assert len({_function(script, name) for script in _SCRIPTS}) == 1, name


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_no_script_fetches_a_release_download_address(script):
    assert "releases/download" not in script.read_text()


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.parent.name + "/" + p.name)
def test_every_request_of_the_download_retries_and_gives_up_on_a_stall(script, tmp_path):
    # A connection never made or a transfer that stops must end in a retry, never hang an install.
    serve_release(tmp_path / "api", _REPO, _TAG, _ASSETS)
    done = _run(script, tmp_path, "asset-1.tar.gz")
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "args").read_text().splitlines()
    assert len(calls) == 3
    for call in calls:
        words = call.split()
        assert int(words[words.index("--retry") + 1]) >= 3, call
        assert int(words[words.index("--connect-timeout") + 1]) > 0, call
        assert int(words[words.index("--speed-limit") + 1]) > 0, call
        assert int(words[words.index("--speed-time") + 1]) > 0, call
