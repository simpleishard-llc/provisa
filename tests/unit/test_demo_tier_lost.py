# Copyright (c) 2026 Kenneth Stott
# Canary: 9fb280a5-ad02-4dce-8b6a-aa25513841bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the demo image's check names a demo the tier answered 500, opens the rest, and shows
what a tier that stops answering was doing.

Docker Image run 49190164019: reproduce was answered 500, the server then closed that connection,
and the check's next request on it ended the run as "Server disconnected without sending a
response"; seven demos were never opened and none was named."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from provisa.api import demo_template_prepare as prepare
from provisa.api.demo_tier_watch import FROZE, TierWatch, machine_memory, peak_resident

pytestmark = pytest.mark.unit

_MEMORY = {"MemTotal": 16000, "MemAvailable": 900}


async def _tier(scope, receive, send) -> None:
    """A tier whose open of ``reproduce`` raises after its 500 is sent, as Starlette re-raises."""
    if scope["type"] != "http":
        return
    await receive()
    path = scope["path"]
    if path.endswith("/opioids/status"):
        await asyncio.sleep(0.6)  # still being answered when the open before it raises
    status, body = 200, {"places_free": 1}
    if path == "/sandboxes/closing":
        status, body = 204, None
    elif scope["method"] == "POST":
        status, body = 200, {"token": "t", "org_id": "sbx1"}
        if path.endswith("/reproduce"):
            status, body = 500, {"detail": "broken"}
    sent = b"" if body is None else json.dumps(body).encode()
    headers = [(b"content-length", str(len(sent)).encode())] if status != 204 else []
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": sent})
    if status == 500:
        await asyncio.sleep(0.2)  # the connection closes after the client has its 500
        raise RuntimeError("the open failed")


@pytest.fixture
def tier():
    server = uvicorn.Server(
        uvicorn.Config(_tier, host="127.0.0.1", port=0, lifespan="off", log_config=None)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert time.monotonic() < deadline, "the stand-in tier did not start"
        time.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(timeout=20)


def test_a_demo_answered_500_is_named_and_the_demos_after_it_are_opened(tier, capsys):
    with prepare.tier_client(tier) as client:
        failed = prepare.open_each(client, ["dataroom", "reproduce", "opioids"], 60)
    assert failed == ['reproduce: 500 {"detail": "broken"}']
    assert "demo opioids: opened" in capsys.readouterr().out


def test_a_tier_that_exited_is_said_with_its_code_and_its_log(tmp_path):
    log = tmp_path / "open.log"
    log.write_text("the last line it wrote\n")
    gone = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
    gone.wait(timeout=60)
    request = httpx.Request("GET", "http://t/public/demos/reproduce/status")
    said = prepare._lost(httpx.ConnectError("refused", request=request), gone, log)
    assert "/public/demos/reproduce/status" in said
    assert "the tier exited (7)" in said and "the last line it wrote" in said


def test_a_tier_that_stops_answering_writes_its_threads_though_one_keeps_the_gil(tmp_path):
    """The stand-in accepts connections and answers none, its one thread in a call that never
    gives up the GIL: only a handler that needs no GIL can write its stack."""
    log = tmp_path / "open.log"
    stuck = (
        "import ctypes, faulthandler, signal, socket\n"
        "faulthandler.register(signal.SIGUSR1, all_threads=True)\n"
        "s = socket.create_server(('127.0.0.1', 0)); print(s.getsockname()[1], flush=True)\n"
        "def keeps_the_gil():\n"
        "    while True: ctypes.PyDLL(None).sleep(60)\n"
        "keeps_the_gil()\n"
    )
    said: list[str] = []
    with log.open("w") as err:
        process = subprocess.Popen(
            [sys.executable, "-c", stuck], stdout=subprocess.PIPE, stderr=err, text=True
        )
    try:
        assert process.stdout is not None
        base = f"http://127.0.0.1:{int(process.stdout.readline())}"
        with TierWatch(
            base,
            process,
            tmp_path / FROZE,
            ask_every=0.05,
            answer_within=0.3,
            memory=lambda: dict(_MEMORY),
            peak=lambda pid: 4321,
            say=said.append,
        ):
            deadline = time.monotonic() + 30
            while "keeps_the_gil" not in log.read_text():
                assert time.monotonic() < deadline, said
                time.sleep(0.05)
    finally:
        process.kill()
        process.wait(timeout=60)
    silent = [line for line in said if "has not answered for" in line]
    assert silent and "'MemAvailable': 900" in silent[0]
    assert "least available: {'MemTotal': 16000, 'MemAvailable': 900}" in said[-2]
    longest = re.fullmatch(
        r"the tier's peak resident memory: 4321 MiB; its longest wait for an answer: ([\d.]+)s",
        said[-1],
    )
    assert longest and float(longest[1]) >= 0.3
    assert (tmp_path / FROZE).read_text().splitlines() == silent


def test_a_tier_that_answers_records_no_freeze(tier, tmp_path):
    said: list[str] = []
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with TierWatch(
            tier,
            alive,
            tmp_path / FROZE,
            ask_every=0.05,
            answer_within=5.0,
            memory=lambda: dict(_MEMORY),
            peak=lambda pid: 4321,
            say=said.append,
        ):
            time.sleep(0.5)
    finally:
        alive.kill()
        alive.wait(timeout=60)
    assert not (tmp_path / FROZE).exists()
    assert len(said) == 3, said
    assert "peak resident memory: 4321 MiB" in said[-1]


def test_the_machines_memory_is_read_from_proc(tmp_path: Path):
    (tmp_path / "meminfo").write_text("MemTotal: 16384000 kB\nMemAvailable: 2048 kB\nDirty: 1 kB\n")
    (tmp_path / "vmstat").write_text("nr_free_pages 5\noom_kill 1\npgmajfault 42\n")
    assert machine_memory(tmp_path) == {
        "MemTotal": 16000,
        "MemAvailable": 2,
        "oom_kill": 1,
        "pgmajfault": 42,
    }


def test_the_tiers_peak_memory_is_read_from_proc_and_is_none_once_it_exited(tmp_path: Path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "status").write_text("Name:\tpython\nVmHWM:\t 4194304 kB\n")
    (tmp_path / "8").mkdir()
    (tmp_path / "8" / "status").write_text("Name:\tpython\nState:\tZ (zombie)\n")
    assert [peak_resident(pid, tmp_path) for pid in (7, 8, 9)] == [4096, None, None]
