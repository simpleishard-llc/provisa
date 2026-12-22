# Copyright (c) 2026 Kenneth Stott
# Canary: 001f327a-2263-42c5-a741-ad01deb6d4c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pip quick start on a clean environment: a fresh venv, one pip install, ``provisa run --demo``.

Each case creates a virtual environment with ``python3.12 -m venv``, installs one requirement with
the venv's own pip (adding PyTorch's CPU index on Linux, as the quick start says), starts
``provisa run --demo`` with HOME in the case's own directory, and then asks the started demo what a
new user asks it: the UI's page, and the quick start's first query over HTTP. Nothing of the
test session's environment reaches the installed Provisa but the ports it is given.

The package comes from one of two places:

- ``pypi``: the current release on PyPI, as a user gets it;
- ``wheel``: the wheel built from this checkout, named by PROVISA_QUICKSTART_WHEEL
  (.github/workflows/pip-quickstart.yml builds it with scripts/build-wheel.sh).

Three requirements are installed: the documented one (commands.REQUIREMENT) and the two shorter
ones the pages gave before it. ``provisa[embedded]`` starts the demo too (docs/cli.md gives it for
``provisa run``); the bare ``provisa`` stops at startup, because the default config's embedding
model needs the ``embedded`` extra's sentence-transformers, so the check holds that refusal.

Run it on a CI runner or a test machine only, by naming it (tests/quickstart/conftest.py):

    .venv/bin/python -m pytest tests/quickstart/test_pip_quickstart.py --no-cov -v
"""

# Requirements: REQ-1126

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from provisa.core.port_lease import lease_ports
from tests.quickstart import commands

pytestmark = [pytest.mark.local_platform]

_INSTALL_SECONDS = 1800
_BOOT_SECONDS = 600
_REQUEST_SECONDS = 120.0
_WHEEL_ENV = "PROVISA_QUICKSTART_WHEEL"

#: The requirements that start the demo: the documented one first.
STARTING = {
    "embedded-demo": commands.REQUIREMENT,
    "embedded": "provisa[embedded]",
}
#: The bare package: no embedding library, so the default config's model is refused at startup.
BARE = "provisa"
REQUIREMENTS = {**STARTING, "plain": BARE}


def _requirement(name: str, source: str) -> str:
    """The pip argument for requirement ``name`` from ``source``."""
    requirement = REQUIREMENTS[name]
    if source == "pypi":
        return requirement
    wheel = os.environ.get(_WHEEL_ENV)
    assert wheel, f"the wheel cases install the wheel named by {_WHEEL_ENV}, which is not set"
    path = Path(wheel).resolve()
    assert path.is_file(), f"{_WHEEL_ENV}={wheel} is not a file"
    return f"{requirement} @ {path.as_uri()}"


def _tail(path: Path, chars: int = 6000) -> str:
    return path.read_text(errors="replace")[-chars:] if path.exists() else ""


def _run_logged(args: list[str], log: Path, env: dict[str, str], timeout: float) -> int:
    with log.open("ab") as out:
        out.write(f"$ {' '.join(args)}\n".encode())
        out.flush()
        return subprocess.run(
            args, stdout=out, stderr=subprocess.STDOUT, env=env, timeout=timeout, check=False
        ).returncode


def _clean_env(home: Path) -> dict[str, str]:
    """A new user's shell: PATH, a locale and a HOME of its own. The licensing sandbox and the
    session's discarding telemetry receiver (tests/conftest.py) are kept, so the installed Provisa
    writes no licensing state and exports nowhere outside the test."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "TMPDIR": str(home / "tmp"),
    }
    for kept in (
        "PROVISA_LICENSING_SANDBOX_DIR",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_PROTOCOL",
    ):
        env[kept] = os.environ[kept]
    return env


def _install(case: Path, requirement: str, env: dict[str, str]) -> Path:
    """``python3.12 -m venv .venv`` and ``pip install <requirement>`` in ``case``; the venv's bin."""
    python = shutil.which("python3.12")
    assert python, "python3.12 is not on PATH: the quick start creates its venv with it"
    log = case / "install.log"
    venv = case / ".venv"
    rc = _run_logged([python, "-m", "venv", str(venv)], log, env, 300)
    assert rc == 0, f"python3.12 -m venv failed:\n{_tail(log)}"
    pip = [str(venv / "bin" / "pip"), "install", requirement]
    if sys.platform == "linux":
        pip += ["--extra-index-url", commands.TORCH_CPU_INDEX]
    _run_logged([str(venv / "bin" / "pip"), "--version"], log, env, 60)
    rc = _run_logged(pip, log, env, _INSTALL_SECONDS)
    assert rc == 0, f"pip install {requirement} failed:\n{_tail(log)}"
    return venv / "bin"


def _start(case: Path, bin_dir: Path, env: dict[str, str]) -> tuple[subprocess.Popen, int, int]:
    """``provisa run --demo`` on leased ports, the browser left closed; (process, api, ui)."""
    api, ui, grpc_port, flight, pgwire, mcp, bolt = lease_ports(7)
    run_env = {
        **env,
        "PATH": f"{bin_dir}:{env['PATH']}",
        "VIRTUAL_ENV": str(bin_dir.parent),
        "GRPC_PORT": str(grpc_port),
        "FLIGHT_PORT": str(flight),
        "PROVISA_PGWIRE_PORT": str(pgwire),
        "PROVISA_PGWIRE_PORTS": ",".join(str(p) for p in lease_ports(10)),
        "PROVISA_MCP_PORT": str(mcp),
        "PROVISA_BOLT_PORT": str(bolt),
        "PROVISA_AIRPORT_PORT": "0",
    }
    log = (case / "provisa.log").open("wb")
    process = subprocess.Popen(
        [
            str(bin_dir / "provisa"),
            "run",
            "--demo",
            "--no-browser",
            "--api-port",
            str(api),
            "--ui-port",
            str(ui),
        ],
        cwd=case,
        env=run_env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return process, api, ui


def _wait_for_ready(process: subprocess.Popen, api: int, log: Path) -> None:
    deadline = time.monotonic() + _BOOT_SECONDS
    while True:
        assert process.poll() is None, (
            f"provisa run --demo exited with {process.returncode}:\n{_tail(log)}"
        )
        try:
            if httpx.get(f"http://127.0.0.1:{api}/ready", timeout=5).status_code == 200:
                return
        except httpx.TransportError:
            pass  # not listening yet: the deadline decides
        assert time.monotonic() < deadline, f"no /ready in {_BOOT_SECONDS}s:\n{_tail(log)}"
        time.sleep(2)


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def _installed(name: str, source: str, tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = tmp_path / "home"
    (home / "tmp").mkdir(parents=True)
    env = _clean_env(home)
    return _install(tmp_path, _requirement(name, source), env), env


@pytest.mark.parametrize("source", ["pypi", "wheel"])
@pytest.mark.parametrize("name", list(STARTING))
def test_quickstart_starts_the_demo(name: str, source: str, tmp_path: Path) -> None:
    bin_dir, env = _installed(name, source, tmp_path)
    process, api, ui = _start(tmp_path, bin_dir, env)
    log = tmp_path / "provisa.log"
    try:
        _wait_for_ready(process, api, log)
        # What a browser asks for: the UI port answers other clients (Neo4j's discovery) too.
        page = httpx.get(
            f"http://127.0.0.1:{ui}/", headers={"Accept": "text/html"}, timeout=_REQUEST_SECONDS
        )
        assert page.status_code == 200, f"the UI answered {page.status_code}:\n{page.text[:2000]}"
        assert "<html" in page.text.lower(), f"the UI's page is not HTML:\n{page.text[:2000]}"
        # The quick start's curl, as given: no headers but the content type.
        resp = httpx.post(
            f"http://127.0.0.1:{api}/data/sql",
            json={"sql": commands.FIRST_QUERY},
            timeout=_REQUEST_SECONDS,
        )
        assert resp.status_code == 200, (
            f"the first query answered {resp.status_code}: {resp.text[:2000]}\n{_tail(log)}"
        )
        rows = resp.json()["data"]["sql"]
        assert len(rows) == 5, f"the first query returned {rows!r}"
    finally:
        _stop(process)


@pytest.mark.parametrize("source", ["pypi", "wheel"])
def test_bare_install_refuses_to_start_naming_the_extra(source: str, tmp_path: Path) -> None:
    """``pip install provisa`` carries no embedding library; startup names what to install."""
    bin_dir, env = _installed("plain", source, tmp_path)
    process, _, _ = _start(tmp_path, bin_dir, env)
    log = tmp_path / "provisa.log"
    try:
        code = process.wait(timeout=_BOOT_SECONDS)
    finally:
        _stop(process)
    text = _tail(log, 20000)
    assert code != 0, f"provisa run --demo exited 0:\n{text}"
    assert "EmbeddingLibraryMissing" in text and "sentence_transformers" in text, text
