# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f2a43-9e7d-4c15-8a2e-5d3c1f7e9b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Files shared by the tier's processes and the node under process per sandbox (REQ-2006, amended
2026-11-30 and 2026-12-05): the node replaces the demo image's record whole when it copies the
image's bundles (scripts/demo_stores.py place), and every process of the tier reading it at the same
moment reads one whole record; an org's declared files are adopted by any number of writers."""

# Requirements: REQ-2006

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from provisa.core import declared_org_files, demo_bundles

_WRITES = 200
_REPO = Path(__file__).resolve().parents[2]


def _stores_tool():
    spec = importlib.util.spec_from_file_location(
        "demo_stores", _REPO / "scripts" / "demo_stores.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _staged(root: Path, version: str) -> Path:
    staged = root / f"staged-{version}"
    (staged / "files" / version).mkdir(parents=True)
    (staged / "demo-image.json").write_text(
        json.dumps({"commit": "a" * 40, "demos": {"files": version}})
    )
    return staged


@pytest.fixture
def bundles(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "demo-bundles"
    root.mkdir()
    monkeypatch.setattr(demo_bundles, "bundles_root", lambda: root)
    return root


def _place_many(tmp_path: Path, bundles: Path, start, count: int) -> None:
    """The node copying the image's bundles again and again, its version alternating."""
    tool = _stores_tool()
    start.wait()
    for i in range(count):
        version = f"v{i % 2}"
        staged = _staged(tmp_path / str(i), version)
        tool.place(staged, bundles)


def test_a_thread_reading_the_record_while_the_node_replaces_it_reads_a_whole_one(
    bundles, tmp_path
):
    _stores_tool().place(_staged(tmp_path / "first", "v0"), bundles)
    start = threading.Barrier(2)
    failures: list[BaseException] = []
    seen: set[str | None] = set()

    def read() -> None:
        try:
            start.wait()
            for _ in range(_WRITES * 5):
                seen.add(demo_bundles.image_version("files"))
        except BaseException as failed:  # recorded for the assertion below
            failures.append(failed)

    reader = threading.Thread(target=read)
    reader.start()
    _place_many(tmp_path, bundles, start, _WRITES)
    reader.join()
    assert failures == []
    assert seen <= {"v0", "v1"}
    # Nothing the node staged is left behind beside the record.
    assert sorted(p.name for p in bundles.iterdir()) == ["demo-image.json", "files"]


#: One process reading the record, begun once the file ``go`` exists.
_PROCESS = """
import sys, time
from pathlib import Path
from provisa.core import demo_bundles

root, go = Path(sys.argv[1]), Path(sys.argv[2])
demo_bundles.bundles_root = lambda: root
while not go.exists():
    time.sleep(0.001)
for _ in range(int(sys.argv[3])):
    assert demo_bundles.image_version("files") in ("v0", "v1")
"""


def test_two_processes_reading_the_record_while_the_node_replaces_it_both_succeed(
    bundles, tmp_path
):
    """As a template's process and a sandbox's: two processes, one record."""
    _stores_tool().place(_staged(tmp_path / "first", "v0"), bundles)
    go = tmp_path / "go"
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", _PROCESS, str(bundles), str(go), str(_WRITES * 5)],
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    start = threading.Barrier(1)
    go.touch()
    _place_many(tmp_path, bundles, start, _WRITES)
    errors = [worker.communicate(timeout=120)[1] for worker in workers]
    assert [worker.returncode for worker in workers] == [0, 0], errors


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
