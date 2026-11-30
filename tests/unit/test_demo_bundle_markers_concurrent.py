# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f2a43-9e7d-4c15-8a2e-5d3c1f7e9b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The demo bundles' marker files under process per sandbox (REQ-2006, amended 2026-11-30): a
template's process and its sandboxes' processes write the same ``<name>/requested`` marker, and
every writer's write succeeds, whatever the others do at the same moment."""

# Requirements: REQ-2006

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from provisa.core import declared_org_files, demo_bundles

_WRITES = 200


def _write_many(root: str, start, write) -> None:
    start.wait()
    for i in range(_WRITES):
        write(Path(root), i)


def _request(root: Path, i: int) -> None:
    del i
    demo_bundles.request("files")


def _linger_then_hold(root: Path, i: int) -> None:
    demo_bundles.linger("files", 1_000_000 + i)
    demo_bundles.hold("files")


@pytest.fixture
def bundles(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "demo-bundles"
    monkeypatch.setattr(demo_bundles, "bundles_root", lambda: root)
    return root


def test_two_threads_writing_the_requested_marker_both_succeed(bundles):
    start = threading.Barrier(2)
    failures: list[BaseException] = []

    def run(write) -> None:
        try:
            _write_many(str(bundles), start, write)
        except BaseException as failed:  # recorded for the assertion below
            failures.append(failed)

    threads = [
        threading.Thread(target=run, args=(_request,)),
        threading.Thread(target=run, args=(_linger_then_hold,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failures == []
    assert demo_bundles._read(bundles / "files" / "requested") == "requested"
    # Nothing a writer staged is left behind beside the marker.
    assert sorted(p.name for p in (bundles / "files").iterdir()) == ["requested"]


#: One process's writes of the marker, begun once the file ``go`` exists.
_PROCESS = """
import sys, time
from pathlib import Path
from provisa.core import demo_bundles

root, go = Path(sys.argv[1]), Path(sys.argv[2])
demo_bundles.bundles_root = lambda: root
while not go.exists():
    time.sleep(0.001)
for _ in range(int(sys.argv[3])):
    demo_bundles.request("files")
"""


def test_two_processes_writing_the_requested_marker_both_succeed(bundles, tmp_path):
    """As a template's process and a sandbox's: two processes, one marker."""
    go = tmp_path / "go"
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", _PROCESS, str(bundles), str(go), str(_WRITES * 5)],
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    go.touch()
    errors = [worker.communicate(timeout=120)[1] for worker in workers]
    assert [worker.returncode for worker in workers] == [0, 0], errors
    assert demo_bundles._read(bundles / "files" / "requested") == "requested"
    assert sorted(p.name for p in (bundles / "files").iterdir()) == ["requested"]


def test_two_threads_adopting_one_declared_org_file_both_succeed(tmp_path, monkeypatch):
    from provisa.core import org_files

    directory = tmp_path / "demo"
    declared = directory / declared_org_files.ORG_FILES_DIRECTORY / "notes.txt"
    declared.parent.mkdir(parents=True)
    folder = tmp_path / "org"
    monkeypatch.setattr(org_files, "folder", lambda _org: folder)
    monkeypatch.setattr(declared_org_files, "declared_org_files", lambda _d: [declared])
    start = threading.Barrier(2)
    failures: list[BaseException] = []

    def adopt() -> None:
        try:
            start.wait()
            for i in range(_WRITES):
                declared.write_text(f"version {i}\n")
                declared_org_files.adopt_declared_org_files("sbx0123456789ab", directory)
        except BaseException as failed:  # recorded for the assertion below
            failures.append(failed)

    threads = [threading.Thread(target=adopt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failures == []
    assert sorted(p.name for p in (folder / "files").iterdir()) == ["notes.txt"]
