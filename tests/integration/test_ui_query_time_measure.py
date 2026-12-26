# Copyright (c) 2026 Kenneth Stott
# Canary: c41e7a92-6d08-4b5f-8e37-f2a9d1b6c054
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The GraphQL explorer's query time, measured (maintainer 2026-12-22): runs
demo/named/perf/bench/ui_query_time.py on a test instance of its own and writes its tables.

The instance is the smoke check's (tests/smoke/test_main_is_startable.py): the default demo on
DuckDB with an embedded PostgreSQL control plane and source, its own home and leased ports. Three
things differ, all for the measurement: its configuration (ui_query_time.yaml) adds the pet store's
pets as a PostgreSQL table, its source database is seeded with them, and the backend is
ui_query_time_server.py, the same application with timing marks. The UI's Vite dev server is
started on the instance's UI port in front of it, as start-ui-install.sh starts it.

The tables go beside the run's junit file (the lane's artifact) and to the log. The test holds that
every request answered the seven pets and that each was accounted for, by the compiled adapter or
by a phase record."""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from demo.named.perf.bench import ui_query_time as bench
from tests.launched_server import launch_server
from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import REPO, UI, Instance

# measure: about five minutes and an npm ci, so it runs only when named (scripts/ci/run_lane.py).
pytestmark = [pytest.mark.integration, pytest.mark.measure]

CONFIG = "demo/named/perf/bench/ui_query_time.yaml"
SERVER = ("ui_query_time_server:app", "--app-dir", "demo/named/perf/bench")
WARM = 50
#: Vite 8's own floor (its package.json engines).
_NODE = ((20, 19), (22, 12))
_VITE_SECONDS = 180


@pytest.fixture(scope="module")
def instance() -> Iterator[Instance]:
    from _pytest.monkeypatch import MonkeyPatch

    seed, spawn = smoke._seed_source_pg, smoke._spawn

    def seeded(password: str) -> str:
        # Appended where the smoke seed ends: connected to the source database as its owner.
        return seed(password) + bench.PG_SEED

    def timed_backend(name: str, args: list[str], log_dir: Path, env: dict[str, str]):
        if "main:app" in args:
            at = args.index("main:app")
            args = [*args[:at], *SERVER, *args[at + 1 :]]
        return spawn(name, args, log_dir, env)

    mp = MonkeyPatch()
    mp.setattr(smoke, "CONFIG", CONFIG)
    mp.setattr(smoke, "_seed_source_pg", seeded)
    mp.setattr(smoke, "_spawn", timed_backend)
    try:
        yield from smoke.instance.__wrapped__()
    finally:
        mp.undo()


def _node_version() -> tuple[int, int]:
    out = subprocess.run(["node", "--version"], capture_output=True, text=True, check=True)
    major, minor = re.match(r"v(\d+)\.(\d+)", out.stdout.strip()).groups()  # type: ignore[union-attr]
    return int(major), int(minor)


@contextmanager
def _vite(instance: Instance) -> Iterator[str]:
    """The UI's dev server on the instance's UI port, proxying /data/ to its backend."""
    node = _node_version()
    assert any(node[0] == f[0] and node >= f for f in _NODE) or node[0] > _NODE[-1][0], (
        f"node {node} is older than Vite 8 needs ({_NODE})"
    )
    if not (UI / "node_modules" / ".bin" / "vite").exists():
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=UI, check=True)
    log = (instance.log_dir / "vite.log").open("wb")
    env = {
        **os.environ,
        "PROVISA_API_PORT": str(instance.api),
        "PROVISA_UI_PORT": str(instance.ui),
    }
    vite = launch_server(
        [str(UI / "node_modules" / ".bin" / "vite"), "--strictPort", "--host", "127.0.0.1"],
        cwd=UI,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{instance.ui}"
    try:
        deadline = time.monotonic() + _VITE_SECONDS
        while True:
            assert vite.poll() is None, (instance.log_dir / "vite.log").read_text()[-4000:]
            try:
                if httpx.get(f"{url}/health", timeout=5).status_code == 200:
                    break
            except httpx.TransportError:
                pass  # not listening yet: the deadline below decides
            assert time.monotonic() < deadline, (instance.log_dir / "vite.log").read_text()
            time.sleep(1)
        yield url
    finally:
        smoke._stop([vite])


def _meta(instance: Instance) -> dict[str, str]:
    sha = subprocess.run(
        ["git", "rev-parse", "--short=10", "HEAD"], cwd=REPO, capture_output=True, text=True
    ).stdout.strip()
    node = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
    return {
        "commit": sha,
        "host": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPUs",
        "python": sys.version.split()[0],
        "node": node,
        "engine": "duckdb (PROVISA_ENGINE), one uvicorn process, compiled listener in front",
        "warm requests a series": str(WARM),
    }


def test_the_explorers_query_time_measured(
    instance: Instance, capsys: pytest.CaptureFixture, request: pytest.FixtureRequest
):
    with _vite(instance) as url:
        results, settled_s = bench.measure(instance.url, url, WARM, phases=True)
        meta = {**_meta(instance), "settled after /ready and Vite (s)": f"{settled_s:.1f}"}
        table = bench.render(results, meta)
        with capsys.disabled():  # the tables in the lane's log, beside its artifact
            print("\n" + table, flush=True)
        # Beside the run's junit file: a lane uploads its own results directory (results/<lane>/),
        # and a directory of results/ that is not a lane's is reported as a lane with no junit.
        out = Path(request.config.option.xmlpath).parent
        out.mkdir(parents=True, exist_ok=True)  # junit writes its file only as the run ends
        (out / "ui-query-time.md").write_text(table)
        (out / "ui-query-time.json").write_text(json.dumps(bench.as_json(results), indent=1))
        for series in results:
            spaced = series.variant is bench.SPACED
            assert len(series.samples) == (bench.SPACED_REQUESTS if spaced else WARM + 1)
            for sample in series.samples:
                assert sample.served_by in ("adapter", "python")
                if sample.served_by == "python":
                    assert sample.record is not None and "handler" in sample.record["phases"]
