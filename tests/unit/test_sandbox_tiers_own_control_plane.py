# Copyright (c) 2026 Kenneth Stott
# Canary: 0d7ef2f8-25e0-4818-aef8-6cf247667890
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006, REQ-918: the sandbox tiers the demo walk starts (tests/integration/
test_sandbox_visitor_walk.py's plain tier, tests/integration/test_sandbox_supervised.py's
supervisor) each have a data directory, and so a master key, of their own. On the session's shared
control plane such a deployment refuses to start once another one has stored a secret there under
another key, so each runs on a control plane of its own. The supervisor keeps the session's Redis,
which its children share; the plain tier takes the embedded Redis its own plane selects.

The demo walk lane runs only in demo-bundles.yml against the bundles it builds; these tests prove
what each tier's server is started with, its process launch stopped before it runs."""

# Requirements: REQ-2006, REQ-918

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.integration import isolated_server
from tests.integration import test_sandbox_supervised as supervised
from tests.integration import test_sandbox_visitor_walk as walk

pytestmark = pytest.mark.unit

_SESSION_DB = "postgresql://session-shared/provisa"


@dataclass
class _Plane:
    url: str
    closed: bool = False

    def close(self) -> None:
        self.closed = True


class _Launched(Exception):
    """Raised in place of the server's process: the environment it would have run with."""

    def __init__(self, env: dict[str, str]) -> None:
        super().__init__("launched")
        self.env = env


def _launch(argv: list[str], **popen: Any) -> None:
    raise _Launched(popen["env"])


@pytest.fixture
def launched(monkeypatch) -> _Plane:
    """The session's shared control plane in the environment, a fresh plane of a tier's own to
    hand out, and process launch replaced by one that reports the environment."""
    plane = _Plane("postgresql://own-plane/provisa_clone")
    monkeypatch.setenv("TENANT_DATABASE_URL", _SESSION_DB)
    monkeypatch.setenv("PLATFORM_DATABASE_URL", _SESSION_DB)
    monkeypatch.setenv("PROVISA_REDIS_EMBEDDED", "0")
    monkeypatch.setattr("tests.pg_control_plane.fresh_control_plane", lambda: plane)
    monkeypatch.setattr(isolated_server, "launch_server", _launch)

    def no_first_start(*_args: object) -> None:
        raise AssertionError(
            "the tier seeded the session's shared plane: it is not on a plane of its own"
        )

    monkeypatch.setattr(isolated_server, "_first_start", no_first_start)
    return plane


def _env_at_start(server: Any) -> dict[str, str]:
    with pytest.raises(_Launched) as started:
        server.start(timeout=1)
    return started.value.env


class _Registry:
    """DemoRegistry's surface _plain_tier uses: the bundle pushed and the stores up."""

    def start(self) -> None: ...

    def push(self, bundle: Path) -> str:
        return str(bundle)

    def start_stores(self, demo: str, bundles: Path) -> Any:
        @dataclass
        class _Done:
            returncode: int = 0
            stdout: str = ""
            stderr: str = ""

        return _Done()

    def stop(self) -> None: ...


def test_the_plain_tier_starts_on_a_control_plane_of_its_own(tmp_path, monkeypatch, launched):
    monkeypatch.setattr("tests.integration.demo_registry.DemoRegistry", _Registry)
    with pytest.raises(_Launched) as started:
        with walk._plain_tier("chinook", tmp_path / "bundle.tar.gz", tmp_path):
            pass
    env = started.value.env
    assert env["TENANT_DATABASE_URL"] == launched.url
    assert env["PLATFORM_DATABASE_URL"] == launched.url
    assert env["PROVISA_DATA_DIR"] == str(tmp_path / "data")
    # The plane's own embedded Redis: the plain tier has no children to share the session's.
    assert env["PROVISA_REDIS_EMBEDDED"] == "1"
    # Its own plane is dropped when the tier stops.
    assert launched.closed


def test_a_plane_given_to_the_plain_tier_is_the_one_it_runs_on(tmp_path, monkeypatch, launched):
    given = _Plane("postgresql://another-deployment/its_plane")
    monkeypatch.setattr("tests.integration.demo_registry.DemoRegistry", _Registry)
    monkeypatch.setattr(isolated_server, "ControlPlane", _Plane)
    with pytest.raises(_Launched) as started:
        with walk._plain_tier("chinook", tmp_path / "b.tar.gz", tmp_path, control_plane=given):  # type: ignore[arg-type]
            pass
    assert started.value.env["TENANT_DATABASE_URL"] == given.url
    # Another deployment's plane is left to its owner.
    assert not given.closed


def test_the_supervisor_starts_on_a_control_plane_of_its_own_and_the_session_s_redis(
    tmp_path, launched
):
    config = tmp_path / "config.yaml"
    walk._cloud_tier_config(config)
    bundles = tmp_path / "data" / "demo-bundles"
    server = supervised._supervisor_server(config, tmp_path, bundles, 40000, 41000, 48)
    env = _env_at_start(server)
    assert env["TENANT_DATABASE_URL"] == launched.url
    assert env["PLATFORM_DATABASE_URL"] == launched.url
    assert env["PROVISA_DATA_DIR"] == str(tmp_path / "data")
    # Its children share the session's Redis with it, not an embedded one in its process.
    assert env["PROVISA_REDIS_EMBEDDED"] == "0"
    assert env["PROVISA_SANDBOX_SUPERVISOR_URL"] == server.base_url
    server.stop_process()
    assert launched.closed
