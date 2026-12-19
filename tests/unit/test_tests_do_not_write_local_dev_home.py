# Copyright (c) 2026 Kenneth Stott
# Canary: b3f70a56-8e2d-4c19-a7d4-0c5e9f1b2a68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tests never write the user's own licensing state — and nothing can relocate a trial.

Every server a test starts evaluates licensing at startup, and licensing persists its trial
anchors and high-water mark in the user's ``~/.provisa`` and the OS per-user data directory: the
maintainer's own installation. Two rules hold together:

* ``PROVISA_HOME`` does not move licensing state. It relocates the ops store and certificates;
  if it also moved the anchors, setting it would start a fresh trial.
* The test session sets ``PROVISA_LICENSING_SANDBOX_DIR``. Under it licensing still READS the
  real anchors and high-water mark — so the trial clock is the real one, and the variable cannot
  be used to reset it — but WRITES only inside the sandbox directory.

Telemetry is the same kind of write: an application built in the test process exports its spans,
metrics and logs to whatever OTLP endpoint it resolves, and the dev-local config names local-dev's
collector. The test session exports to a receiver of its own instead."""

# Requirements: REQ-1135, REQ-1136

from __future__ import annotations

import datetime
import os
from pathlib import Path

import pytest

from provisa.licensing import anchors, license as license_mod, monotonic
from provisa.licensing.machine_id import stable_machine_id
from provisa.licensing.state import evaluate

_DAY = 86400


def _epoch(day: datetime.date) -> float:
    return float(day.toordinal() * _DAY)


@pytest.fixture
def a_users_home(tmp_path, monkeypatch):
    """A stand-in for the user's real home, holding an installation first used 400 days ago."""
    home = tmp_path / "user-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("PROVISA_LICENSING_SANDBOX_DIR", raising=False)
    monkeypatch.delenv("PROVISA_HOME", raising=False)
    # These cases are about the sandbox reading a real trial clock: the session's pinned clock
    # (tests/conftest.py) is lifted for them.
    monkeypatch.delenv("PROVISA_LICENSING_FIRST_SEEN", raising=False)
    today = datetime.date.today()
    first_use = today - datetime.timedelta(days=400)
    evaluate(now_epoch=_epoch(first_use), today_iso=first_use.isoformat())
    return home, today, first_use


def _snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        str(p.relative_to(root)): (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_provisa_home_does_not_move_the_trial(a_users_home, tmp_path, monkeypatch):
    home, today, first_use = a_users_home
    real_paths = anchors.default_anchor_paths()
    monkeypatch.setenv("PROVISA_HOME", str(tmp_path / "relocated"))

    assert anchors.default_anchor_paths() == real_paths
    assert monotonic.default_highwater_path() == home / ".provisa" / "highwater.json"
    state = evaluate(now_epoch=_epoch(today), today_iso=today.isoformat())
    assert state.first_seen == first_use.isoformat()
    assert state.trial_expired
    assert not (tmp_path / "relocated").exists()


def test_the_sandbox_reads_the_real_trial_and_writes_only_itself(
    a_users_home, tmp_path, monkeypatch
):
    home, today, first_use = a_users_home
    before = _snapshot(home)
    assert before, "the stand-in installation wrote its anchors"
    sandbox = tmp_path / "sandbox"
    monkeypatch.setenv("PROVISA_LICENSING_SANDBOX_DIR", str(sandbox))

    state = evaluate(now_epoch=_epoch(today), today_iso=today.isoformat())

    # The trial clock is the real installation's: the sandbox cannot be used to restart it.
    assert state.first_seen == first_use.isoformat()
    assert state.trial_expired
    # ...and not one byte of the real installation was written.
    assert _snapshot(home) == before
    assert (sandbox / "highwater.json").exists()
    assert (sandbox / "anchor.json").exists()


def test_the_sandbox_cannot_roll_the_clock_back_past_the_real_high_water(
    a_users_home, tmp_path, monkeypatch
):
    home, today, first_use = a_users_home
    evaluate(now_epoch=_epoch(today), today_iso=today.isoformat())  # the real mark is now today
    monkeypatch.setenv("PROVISA_LICENSING_SANDBOX_DIR", str(tmp_path / "sandbox"))
    earlier = first_use + datetime.timedelta(days=1)
    state = evaluate(now_epoch=_epoch(earlier), today_iso=earlier.isoformat())
    assert state.trial_expired  # measured against the real high-water mark, not the fake "now"


def test_a_fresh_sandbox_directory_is_not_a_fresh_trial(a_users_home, tmp_path, monkeypatch):
    _home, today, first_use = a_users_home
    for name in ("one", "two"):
        monkeypatch.setenv("PROVISA_LICENSING_SANDBOX_DIR", str(tmp_path / name))
        state = evaluate(now_epoch=_epoch(today), today_iso=today.isoformat())
        assert state.first_seen == first_use.isoformat()


def test_a_license_installed_under_the_sandbox_stays_in_it(a_users_home, tmp_path, monkeypatch):
    home, _today, _first = a_users_home
    sandbox = tmp_path / "sandbox"
    monkeypatch.setenv("PROVISA_LICENSING_SANDBOX_DIR", str(sandbox))
    assert license_mod.default_license_path() == sandbox / "license.json"
    assert home not in license_mod.default_license_path().parents


# --- the guard on THIS test session -------------------------------------------------------------


def test_this_session_runs_licensing_in_a_sandbox():
    sandbox = Path(os.environ["PROVISA_LICENSING_SANDBOX_DIR"]).resolve()
    assert sandbox.is_dir()
    real = (Path.home() / ".provisa").resolve()
    assert real not in (sandbox, *sandbox.parents)


def test_evaluating_licensing_leaves_the_real_locations_untouched():
    # Checked BEFORE anything is written: were the sandbox missing, evaluate() below would be
    # writing the real installation, and this test must fail without doing that.
    assert os.environ.get("PROVISA_LICENSING_SANDBOX_DIR")
    real = [monotonic.default_highwater_path(), *anchors.default_anchor_paths()]
    assert all(Path.home() in p.parents for p in real)
    before = {p: (p.stat().st_mtime_ns if p.exists() else None) for p in real}
    # The session's pin, as conftest set it when the session began: a session that runs past
    # midnight began on an earlier day than this test's.
    pinned = os.environ.get("PROVISA_LICENSING_FIRST_SEEN")

    today = datetime.date.today()
    evaluate(now_epoch=_epoch(today), today_iso=today.isoformat())

    assert {p: (p.stat().st_mtime_ns if p.exists() else None) for p in real} == before
    sandbox = Path(os.environ["PROVISA_LICENSING_SANDBOX_DIR"])
    assert monotonic.read_highwater(sandbox / "highwater.json") >= _epoch(today)
    # The session's trial clock is pinned (tests/conftest.py): its first-use date is the pin, read
    # from no anchor and written to none.
    assert pinned is not None and pinned <= today.isoformat()
    assert os.environ.get("PROVISA_LICENSING_FIRST_SEEN") == pinned
    assert anchors.read_anchor(sandbox / "anchor.json", stable_machine_id()) is None


def test_a_spawned_test_server_inherits_the_sandbox():
    """IsolatedServer builds the server's environment from os.environ, so the servers tests
    spawn run licensing in the session's sandbox; the worker-boot harness, which is also run as
    a script outside any test session, names a sandbox of its own."""
    import inspect

    from tests.integration import isolated_server, worker_boot_harness

    assert "**os.environ," in inspect.getsource(isolated_server.IsolatedServer.start)
    assert '"PROVISA_LICENSING_SANDBOX_DIR": os.path.join(self.data_dir' in inspect.getsource(
        worker_boot_harness.WorkerBoot.start
    )


def test_an_app_built_in_the_test_process_exports_to_the_sessions_receiver(monkeypatch):
    """The session's default config is the dev-local one (tests/conftest.py), whose OTLP endpoint
    is local-dev's collector. What an in-process application resolves on that config is the test
    session's own receiver — a port leased by this session, answering in this process."""
    import urllib.request
    from urllib.parse import urlparse

    import yaml

    from provisa.api.otel_setup import exporter_settings
    from provisa.core import settings_registry
    from provisa.core.port_lease import LEASE_FIRST, LEASE_LAST

    repo = Path(__file__).resolve().parents[2]
    dev_config = yaml.safe_load((repo / "config" / "provisa.yaml").read_text())
    local_dev_endpoint = dev_config["observability"]["endpoint"]
    assert urlparse(local_dev_endpoint).port == 4319  # the endpoint this guard is about

    monkeypatch.setattr(settings_registry, "_config", dev_config)
    endpoint, _service, protocol = exporter_settings()

    assert endpoint == os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"]
    assert endpoint != local_dev_endpoint
    session = urlparse(endpoint)
    assert session.hostname == "127.0.0.1"
    assert LEASE_FIRST <= (session.port or 0) <= LEASE_LAST
    assert protocol == "http/protobuf"
    # Something of this session's answers there, so an export is accepted and goes nowhere else.
    request = urllib.request.Request(f"{endpoint}/v1/traces", data=b"", method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - loopback
        assert response.status == 200


# --- the trace folder ---------------------------------------------------------------------------


def test_this_session_lands_traces_outside_the_real_home():
    """A native engine lands its traces under the telemetry folder, ~/.provisa/telemetry by
    default: local-dev's own. The session names one of its own, forced as PROVISA_HOME is."""
    from provisa.observability.ops_schema import telemetry_dir

    folder = Path(telemetry_dir()).resolve()
    real = (Path.home() / ".provisa").resolve()
    assert real not in (folder, *folder.parents)
    assert Path(os.environ["PROVISA_TELEMETRY_DIR"]).resolve() == folder


def test_every_server_a_test_starts_names_a_telemetry_folder_of_its_own():
    """Each server compacts its trace folder every minute; servers sharing one compacted each
    other's files (four e2e backends in ~/.provisa/telemetry multiplied a day's rows minute by
    minute). Every harness that starts a server gives it its own folder."""
    import inspect

    from tests.integration import isolated_server, worker_boot_harness

    assert '"PROVISA_TELEMETRY_DIR":' in inspect.getsource(isolated_server.IsolatedServer.start)
    assert '"PROVISA_TELEMETRY_DIR": os.path.join(self.data_dir' in inspect.getsource(
        worker_boot_harness.WorkerBoot.start
    )
    repo = Path(__file__).resolve().parents[2]
    conftest = (repo / "tests" / "conftest.py").read_text()
    live = conftest[conftest.index("server_env = {") :]
    assert '"PROVISA_TELEMETRY_DIR":' in live[: live.index("}")]
    playwright = (repo / "provisa-ui" / "playwright.config.ts").read_text()
    servers = playwright.count("exec .venv/bin/uvicorn main:app")
    assert servers == 3  # core backends' entry, fresh-install backend's, Trino backend's
    assert playwright.count("PROVISA_TELEMETRY_DIR: path.resolve(") == servers
    assert 'PROVISA_TELEMETRY_DIR: path.resolve(E2E_FRESH_DATA_DIR, "telemetry"),' in playwright


# --- the e2e backends ---------------------------------------------------------------------------


def _playwright_config() -> str:
    repo = Path(__file__).resolve().parents[2]
    return (repo / "provisa-ui" / "playwright.config.ts").read_text()


def test_every_e2e_backend_names_a_home_of_its_own():
    """The Playwright backends are the test instance too. Each gets, under its own data dir: a
    PROVISA_HOME (the MCP TLS certificates, provisa/api/mcp/tls.py, else ~/.provisa/certs), a
    licensing sandbox (the trial anchors and high-water mark, else ~/.provisa), and the test key
    store (the encryption master key is read from the keyring before PROVISA_ENCRYPTION_KEY, and
    the OS keychain is local-dev's)."""
    playwright = _playwright_config()
    helper = playwright[playwright.index("function homeEnvFor(dataDir: string)") :]
    helper = helper[: helper.index("\n}\n")]
    assert "PROVISA_HOME: dataDir," in helper
    assert 'PROVISA_LICENSING_SANDBOX_DIR: path.resolve(dataDir, "licensing"),' in helper
    assert 'PYTHON_KEYRING_BACKEND: "tests._memory_keyring.MemoryKeyring",' in helper
    servers = playwright.count("exec .venv/bin/uvicorn main:app")
    assert servers == 3  # core backends' entry, fresh-install backend's, Trino backend's
    assert playwright.count("...homeEnvFor(") == servers
    assert "...homeEnvFor(b.dataDir)," in playwright
    assert "...homeEnvFor(E2E_FRESH_DATA_DIR)," in playwright
    assert "...homeEnvFor(E2E_TRINO_DATA_DIR)," in playwright


def test_the_e2e_key_store_loads_in_a_backend_and_writes_its_data_dir(tmp_path):
    """A backend runs from the repo root (``cd ..``), with uvicorn's app dir (the root) first on
    the path: there the key store the config names loads, and a key stored lands in the backend's
    own data dir, not the OS keychain."""
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[2]
    probe = (
        "import sys; sys.path.insert(0, '');"
        "import keyring; keyring.set_password('provisa', 'probe', 'k');"
        "print(type(keyring.get_keyring()).__name__, keyring.get_password('provisa', 'probe'))"
    )
    env = {
        **os.environ,
        "PROVISA_DATA_DIR": str(tmp_path),
        "PYTHON_KEYRING_BACKEND": "tests._memory_keyring.MemoryKeyring",
        "PYTHONPATH": "",
    }
    out = subprocess.run(  # noqa: S603 - the venv's interpreter, a fixed probe
        [sys.executable, "-I", "-c", probe], cwd=repo, env=env, capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["MemoryKeyring", "k"]
    assert (tmp_path / "test-keyring.json").is_file()


def test_this_session_keeps_mcp_certificates_outside_the_real_home():
    from provisa.api.mcp.tls import _cert_dir

    folder = _cert_dir().resolve()
    real = (Path.home() / ".provisa").resolve()
    assert real not in (folder, *folder.parents)


def test_every_e2e_backend_names_pgwire_ports_of_its_own():
    """A source's pgwire server, left to scan up from 5433, reaches the ports another backend's
    servers (and local-dev's) take: two backends starting one at once both found 5433 free. Each
    backend names a block of its own (REQ-955)."""
    playwright = _playwright_config()
    servers = playwright.count("exec .venv/bin/uvicorn main:app")
    assert playwright.count("PROVISA_PGWIRE_PORTS: pgwirePorts(") == servers
    assert "PROVISA_PGWIRE_PORTS: pgwirePorts(b.worker)," in playwright
    # The Trino backend's block is past every core worker's.
    assert "PROVISA_PGWIRE_PORTS: pgwirePorts(E2E_WORKERS)," in playwright


def test_the_e2e_pgwire_ports_are_outside_the_pytest_lease_range():
    """A pytest session on the same machine leases ports from provisa/core/port_lease.py's range; an e2e
    backend's pgwire block inside it could be handed to a test stack while the backend uses it."""
    import re

    from provisa.core.port_lease import LEASE_LAST

    playwright = _playwright_config()
    base = int(re.search(r"PROVISA_E2E_PGWIRE_PORTS_BASE \?\? (\d+)\)", playwright).group(1))
    # Every block the config hands out (core workers, then the Trino backend's) counts up from the
    # base, so all of them are clear of the lease range when the base is past it.
    assert base > LEASE_LAST
