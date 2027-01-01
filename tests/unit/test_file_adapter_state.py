# Copyright (c) 2026 Kenneth Stott
# Canary: 73e8e844-0342-4a8d-be30-3d9e39f4519e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-788: what the file adapter made of a files source's files is found again only by a server
started on the same files, and is removed once no running server holds it."""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.core.models import Source, SourceType
from provisa.federation import pgwire_replica as pr
from provisa.file_source.adapter_state import hold_adapter_state


@pytest.fixture
def folder(tmp_path) -> Path:
    made = tmp_path / "drop"
    (made / "sub").mkdir(parents=True)
    (made / "a.csv").write_text("id\n1\n")
    (made / "sub" / "b.csv").write_text("id\n2\n")
    return made


def _kept(at: Path, operand: dict) -> Path:
    """The directory a server that has stopped again was given, with a table made in it."""
    state = hold_adapter_state(at, operand)
    (state.path / "made.parquet").write_text("rows")
    state.release()
    return state.path


def test_a_server_started_on_the_same_files_finds_what_was_made_of_them(tmp_path, folder):
    operand = {"directory": str(folder)}
    first = _kept(tmp_path / "at", operand)
    again = hold_adapter_state(tmp_path / "at", operand)
    assert again.path == first and (first / "made.parquet").exists()


def _narrowed(folder: Path, operand: dict) -> None:
    operand["glob"] = "a*.csv"


def _moved(folder: Path, operand: dict) -> None:
    operand["directory"] = str(folder / "sub")


def _deleted(folder: Path, operand: dict) -> None:
    (folder / "sub" / "b.csv").unlink()


def _added(folder: Path, operand: dict) -> None:
    (folder / "c.csv").write_text("id\n3\n")


def _rewritten(folder: Path, operand: dict) -> None:
    (folder / "a.csv").write_text("id\n1\n9\n")


def _linked_out(folder: Path, operand: dict) -> None:
    beside = folder.parent / "beside.csv"
    (folder / "a.csv").rename(beside)
    (folder / "a.csv").symlink_to(beside)


@pytest.mark.parametrize(
    "change",
    [_narrowed, _moved, _deleted, _added, _rewritten, _linked_out],
    ids=lambda c: c.__name__,
)
def test_a_server_started_on_other_files_finds_nothing_made_before(tmp_path, folder, change):
    operand = {"directory": str(folder)}
    before = _kept(tmp_path / "at", operand)
    change(folder, operand)
    now = hold_adapter_state(tmp_path / "at", operand)
    assert list(now.path.iterdir()) == []
    assert not before.exists()


def test_a_directory_a_running_server_holds_is_left(tmp_path, folder):
    at, operand = tmp_path / "at", {"directory": str(folder)}
    running, beside_it = hold_adapter_state(at, operand), hold_adapter_state(at, operand)
    assert running.path == beside_it.path
    running.release()
    _deleted(folder, operand)
    other = hold_adapter_state(at, operand)
    assert beside_it.path.exists() and other.path != beside_it.path
    beside_it.release()
    other.release()
    hold_adapter_state(at, operand)
    assert not beside_it.path.exists()


def test_what_was_kept_before_directories_were_named_by_their_files_is_removed(tmp_path, folder):
    old = tmp_path / "at" / ".aperio" / "src" / ".parquet_cache"
    old.mkdir(parents=True)
    hold_adapter_state(tmp_path / "at", {"directory": str(folder)})
    assert not old.exists()


def test_a_source_of_one_file_is_known_by_that_file(tmp_path, folder):
    operand = {"directory": str(folder / "a.csv")}
    before = _kept(tmp_path / "at", operand)
    _rewritten(folder, operand)
    assert hold_adapter_state(tmp_path / "at", operand).path != before


def test_the_server_of_a_files_source_works_in_the_directory_of_its_files(
    tmp_path, folder, monkeypatch
):
    monkeypatch.setattr(pr, "server_state_dir", lambda *_a: tmp_path / "state")
    (tmp_path / "bundle" / "bin").mkdir(parents=True)
    process = SimpleNamespace(
        poll=lambda: None, terminate=lambda: None, wait=lambda _timeout: None, pid=0
    )
    replica = pr.ConnectorReplica(
        Source(id="drop", type=SourceType.files, path=str(folder)),
        resolver=SimpleNamespace(resolve=lambda _spec: tmp_path / "bundle"),
        spawn=lambda *_a, **_k: process,
        health_check=lambda *_a: True,
        port_is_free=lambda _port: True,
    )

    def _works_in() -> Path:
        replica.start()
        assert replica._server is not None and replica._server._model is not None
        return Path(replica._server._model["schemas"][0]["operand"]["baseDirectory"])

    first = _works_in()
    assert first.parent == tmp_path / "state" / pr.FILE_ADAPTER_DIR_NAME
    replica.close()
    assert _works_in() == first
    replica.close()
    os.unlink(folder / "a.csv")
    assert _works_in() != first and not first.exists()
    replica.close()
