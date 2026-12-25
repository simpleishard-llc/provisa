# Copyright (c) 2026 Kenneth Stott
# Canary: 0c6458a6-c2ae-4dba-9aa3-bc397b9ab6d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The clean-install check's steps, shared by its two package sources.

Each case creates a virtual environment with ``python3.12 -m venv``, installs one requirement with
the venv's own pip (adding PyTorch's CPU index on Linux, as the quick start says), starts
``provisa run --demo`` with HOME in the case's own directory, and then asks the started demo what a
new user asks it: the UI's page, and the quick start's first query over HTTP. Nothing of the
test session's environment reaches the installed Provisa but the ports it is given.

The package comes from one of two places, each with its own test file:

- test_pip_quickstart.py: the current release on PyPI, as a user gets it;
- test_pip_quickstart_wheel.py: the wheel built from this checkout, named by
  PROVISA_QUICKSTART_WHEEL (.github/workflows/pip-quickstart.yml builds it with
  scripts/build-wheel.sh). It runs only in that workflow, the one place the wheel is built.

Three requirements are installed, and each starts the demo: the documented bare ``provisa``
(commands.REQUIREMENT, REQ-2443) and the two with extras the pages gave before it. The bare install
has no embedding library (the vector extra's sentence-transformers), so on it a use of the default
config's embedding model, a catalog search, is refused naming the extra.
"""

# Requirements: REQ-1126, REQ-2443

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from provisa.core.port_lease import lease_ports
from provisa.runtime_deps.stage_pgwire_bundles import SEED_ENV
from tests.launched_server import launch_server
from tests.quickstart import commands

_INSTALL_SECONDS = 1800
_BOOT_SECONDS = 600
_REQUEST_SECONDS = 120.0

#: The requirements that start the demo: the documented one first.
STARTING = {
    "bare": commands.REQUIREMENT,
    "embedded-demo": "provisa[embedded,demo]",
    "embedded": "provisa[embedded]",
}
#: The requirements without the vector extra: a catalog search is refused naming it.
WITHOUT_VECTOR = {commands.REQUIREMENT}
#: The bare package as the current PyPI release has it: v0.1.0-alpha.519 predates REQ-2443 and
#: refuses the default config's embedding model at startup (run 51149019128), so the PyPI file
#: checks that refusal and starts the demo with the extras only. The wheel built from this
#: checkout starts the demo bare (STARTING). The PyPI file moves to STARTING with the first
#: release that carries REQ-2443.
BARE = commands.REQUIREMENT
STARTING_RELEASED = {name: req for name, req in STARTING.items() if req != BARE}


def _tail(path: Path, chars: int = 6000) -> str:
    return path.read_text(errors="replace")[-chars:] if path.exists() else ""


def _run_logged(args: list[str], log: Path, env: dict[str, str], timeout: float) -> int:
    with log.open("ab") as out:
        out.write(f"$ {' '.join(args)}\n".encode())
        out.flush()
        return subprocess.run(
            args, stdout=out, stderr=subprocess.STDOUT, env=env, timeout=timeout, check=False
        ).returncode


def _clean_env(home: Path, tmp: Path) -> dict[str, str]:
    """A new user's shell: PATH, a locale, and a HOME and TMPDIR of its own. The licensing sandbox
    and the session's discarding telemetry receiver (tests/conftest.py) are kept, so the installed
    Provisa writes no licensing state and exports nowhere outside the test.

    The runner's pgwire bundle seed (``SEED_ENV``) is kept when the session names one: the
    quick start workflow restores the bundles its priming job staged and names them, so the
    install's real stager copies them and asks Maven Central nothing (run 51115934409: HTTP 429).
    Without one the stager fetches as a user's install does: the design, as tests/pgwire_bundles.py
    gives an image build its bundles only when named, not a fallback."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "TMPDIR": str(tmp),
    }
    for kept in (
        "PROVISA_LICENSING_SANDBOX_DIR",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_PROTOCOL",
    ):
        env[kept] = os.environ[kept]
    if SEED_ENV in os.environ:
        env[SEED_ENV] = os.environ[SEED_ENV]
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
    process = launch_server(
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


@contextmanager
def case_env(tmp_path: Path) -> Iterator[dict[str, str]]:
    """The case's shell: HOME in ``tmp_path``, and a TMPDIR of its own outside it, as short as a
    login's /tmp. The embedded PostgreSQL opens its unix socket in its data directory under HOME,
    or in TMPDIR when that path is too long for a socket (107 bytes on Linux). A CI case directory
    is long enough to rule out both under ``tmp_path`` (pip quick start run 51110256406)."""
    home = tmp_path / "home"
    home.mkdir()
    tmp = Path(tempfile.mkdtemp(prefix="pq-"))
    try:
        yield _clean_env(home, tmp)
    finally:
        shutil.rmtree(tmp)


def check_starts_the_demo(requirement: str, tmp_path: Path) -> None:
    """``pip install <requirement>`` starts the demo: the UI's page and the first query answer."""
    with case_env(tmp_path) as env:
        bin_dir = _install(tmp_path, requirement, env)
        process, api, ui = _start(tmp_path, bin_dir, env)
        log = tmp_path / "provisa.log"
        try:
            _wait_for_ready(process, api, log)
            # What a browser asks for: the UI port answers other clients (Neo4j's discovery) too.
            page = httpx.get(
                f"http://127.0.0.1:{ui}/", headers={"Accept": "text/html"}, timeout=_REQUEST_SECONDS
            )
            assert page.status_code == 200, (
                f"the UI answered {page.status_code}:\n{page.text[:2000]}"
            )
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
            if requirement.split(" @ ", 1)[0] in WITHOUT_VECTOR:
                _check_search_refused_naming_the_extra(api, log)
        finally:
            _stop(process)


def check_bare_install_refuses(requirement: str, tmp_path: Path) -> None:
    """The current PyPI release: ``pip install provisa`` carries no embedding library, and startup
    stops naming what to install."""
    with case_env(tmp_path) as env:
        bin_dir = _install(tmp_path, requirement, env)
        process, _, _ = _start(tmp_path, bin_dir, env)
        log = tmp_path / "provisa.log"
        try:
            code = process.wait(timeout=_BOOT_SECONDS)
        finally:
            _stop(process)
        text = _tail(log, 20000)
        assert code != 0, f"provisa run --demo exited 0:\n{text}"
        assert "EmbeddingLibraryMissing" in text and "sentence_transformers" in text, text


def _check_search_refused_naming_the_extra(api: int, log: Path) -> None:
    """A catalog search embeds with the default config's local model; without the vector extra
    it is refused by name, naming the extra that installs the library (REQ-2443)."""
    resp = httpx.post(
        f"http://127.0.0.1:{api}/admin/mcp/search-catalog",
        json={"query": "pet inquiries", "k": 3},
        timeout=_REQUEST_SECONDS,
    )
    assert resp.status_code == 422, (
        f"the catalog search answered {resp.status_code}: {resp.text[:2000]}\n{_tail(log)}"
    )
    body = resp.json()
    assert body["code"] == "ai_models.embedding_library_missing", body
    assert body["params"]["extra"] == "vector", body
    assert "pip install 'provisa[vector]'" in body["detail"], body
