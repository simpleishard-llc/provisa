# Copyright (c) 2026 Kenneth Stott
# Canary: 3b0d6c1e-8f41-4a5e-9c2d-7e5a1f0b9d43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A files-source glob table registered after its source's server started is served (REQ-788).

The server's file adapter merges a glob table from every file its glob matches, under the table's
registered name, in the model the server is started with. The source's discovery starts the
server before any glob table is registered, so a glob table registered then (the Register Table
form's "Or files matching") was in no model: a read of it named a relation the server never
served ("Table with name complaints does not exist! Did you mean _src_test.test.complaints_2026_09").
Each schema build gives the server the glob tables now registered, and starts it again where they
changed, the engine letting go of its attach of the source."""

# Requirements: REQ-788

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.federation import served_tables


@pytest.fixture(autouse=True)
def _fresh_record(monkeypatch):
    monkeypatch.setattr(served_tables, "_GLOB_TABLES", {})
    monkeypatch.setattr(served_tables, "_SERVED_TABLES", {})


def _files_source(path: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="test", type=SimpleNamespace(value="files"), path=path, password=None, mapping={}
    )


def _glob_row(glob: str = "complaints_2026_*.csv", column: str | None = None) -> dict:
    """A registered-table row as the model store holds it (registry_view)."""
    return {
        "source_id": "test",
        "schema_name": "test",
        "table_name": "complaints",
        "file_glob": glob,
        "source_file_column": column,
    }


def test_a_registered_glob_table_is_one_relation_under_its_registered_name(tmp_path: Path):
    from provisa.federation.pgwire_replica import _files_operand

    (tmp_path / "complaints_2026_09.csv").write_text("id\n1\n")
    (tmp_path / "complaints_2026_10.csv").write_text("id\n2\n")
    specs = served_tables.file_glob_specs([_glob_row(column="source_file")])
    assert specs == {
        "test": [
            {
                "name": "complaints",
                "file_glob": "complaints_2026_*.csv",
                "source_file_column": "source_file",
            }
        ]
    }
    source = _files_source(str(tmp_path))
    source.file_glob_tables = specs["test"]
    operand = _files_operand(source)
    assert operand["tables"] == [
        {
            "name": "complaints",
            "url": str(tmp_path.resolve() / "complaints_2026_*.csv"),
            "sourceFileColumn": "source_file",
        }
    ]


def test_a_changed_glob_registration_is_a_change_and_the_same_one_is_not():
    assert served_tables.serve_glob_tables("test", []) is False
    spec = {"name": "complaints", "file_glob": "complaints_2026_*.csv"}
    assert served_tables.serve_glob_tables("test", [spec]) is True
    assert served_tables.serve_glob_tables("test", [spec]) is False
    assert served_tables.serve_glob_tables("test", [{**spec, "source_file_column": "f"}]) is True
    assert served_tables.serve_glob_tables("test", []) is True


@pytest.mark.asyncio
async def test_a_glob_table_registered_later_restarts_the_server_and_reattaches_the_source(
    monkeypatch, tmp_path: Path
):
    from provisa.api import app_rebuild
    from provisa.api.admin import schema_common

    calls: list[tuple[str, str]] = []

    async def restart(model):
        calls.append(("restart", model.id))

    monkeypatch.setattr(schema_common, "restart_source_server", restart)
    engine = SimpleNamespace(
        drop_source=lambda source_id, catalog_name: calls.append(("drop", catalog_name)),
        register_source=lambda source, password, catalog_name, made_at: calls.append(
            ("register", catalog_name)
        ),
    )
    # The configuration file declares a per-file table; the glob table is registered through the
    # admin API, so it is a model-store row in state.tables and never in config.tables.
    state = SimpleNamespace(
        config=SimpleNamespace(
            sources=[_files_source(str(tmp_path))],
            tables=[SimpleNamespace(**{**_glob_row(), "table_name": "other", "file_glob": None})],
        ),
        tables=[],
        runtime_sources={},
        federation_engine=engine,
        source_catalogs={"test": "_src_test"},
        _active_runtime=lambda: SimpleNamespace(sources_at=1),
    )
    # The source discovered, its per-file tables only: nothing to start again.
    await app_rebuild.serve_registered_tables(state)
    assert calls == []
    # A glob table registered: the server is started again with it, and the source attached anew.
    state.tables = [_glob_row()]
    await app_rebuild.serve_registered_tables(state)
    assert calls == [("restart", "test"), ("drop", "_src_test"), ("register", "_src_test")]
    # Unchanged: left running.
    await app_rebuild.serve_registered_tables(state)
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_a_glob_table_on_a_files_source_created_in_the_admin_restarts_its_server(
    monkeypatch, tmp_path: Path
):
    """Sources > New source makes a ``sources`` row (AppState.runtime_sources), never one of the
    configuration file's sources: its server, started by the Register Table form's discovery, is
    started again with the glob table registered from it."""
    from provisa.api import app_rebuild
    from provisa.api.admin import schema_common

    calls: list[tuple[str, str]] = []

    async def restart(model):
        calls.append(("restart", model.id))
        assert model.path == str(tmp_path)

    monkeypatch.setattr(schema_common, "restart_source_server", restart)
    engine = SimpleNamespace(
        drop_source=lambda source_id, catalog_name: calls.append(("drop", catalog_name)),
        register_source=lambda source, password, catalog_name, made_at: calls.append(
            ("register", catalog_name)
        ),
    )
    row = {
        "id": "test",
        "type": "files",
        "path": str(tmp_path),
        "password_ref": "",  # sources.password_ref is NOT NULL DEFAULT ''
        "region": None,
    }
    state = SimpleNamespace(
        config=SimpleNamespace(sources=[], tables=[]),
        tables=[],
        runtime_sources={"test": row},
        federation_engine=engine,
        source_catalogs={"test": "_src_test"},
        _active_runtime=lambda: SimpleNamespace(sources_at=1),
    )
    await app_rebuild.serve_registered_tables(state)
    assert calls == []
    state.tables = [_glob_row()]
    await app_rebuild.serve_registered_tables(state)
    assert calls == [("restart", "test"), ("drop", "_src_test"), ("register", "_src_test")]
    await app_rebuild.serve_registered_tables(state)
    assert len(calls) == 3


def test_a_server_started_by_any_caller_serves_the_recorded_glob_tables(monkeypatch, tmp_path):
    """After a restart the files server is started by whichever caller asks first -- a discovery
    call or a replica build holding the source built from its ``sources`` row, which carries no
    glob tables. The server is kept for the life of the process, so one started from that copy
    never served the registered glob table. Every start reads the glob tables the build
    recorded."""
    from provisa.core.repositories.source import source_from_row
    from provisa.federation import pgwire_replica

    monkeypatch.setattr(pgwire_replica, "_ENDPOINTS", {})
    spec = {"name": "complaints", "file_glob": "complaints_2026_*.csv", "source_file_column": None}
    served_tables.serve_glob_tables("test", [spec])
    row = {"id": "test", "type": "files", "path": str(tmp_path), "password_ref": ""}
    for caller_copy in (source_from_row(row), _files_source(str(tmp_path))):
        assert not getattr(caller_copy, "file_glob_tables", None)
        monkeypatch.setattr(pgwire_replica, "_ENDPOINTS", {})
        replica = pgwire_replica._endpoint_replica(caller_copy)
        assert replica._source.file_glob_tables == [spec]
        (tmp_path / "complaints_2026_09.csv").write_text("id\n1\n")
        assert pgwire_replica._files_operand(replica._source)["tables"] == [
            {"name": "complaints", "url": str(tmp_path.resolve() / "complaints_2026_*.csv")}
        ]
