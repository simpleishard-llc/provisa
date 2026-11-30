# Copyright (c) 2026 Kenneth Stott
# Canary: 047bd510-30ae-4224-ac23-c58ed645c017
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every built-in source is typed by a source type that has a descriptor (REQ-2251).

The derived source (``__derived__``, REQ-1328) was typed by the federation engine's name, which
is no source type: on an engine whose name no source type shares (``postgres``, ``db2``) every
descriptor lookup of one of its tables raised ``KeyError: source type 'postgres' has no
descriptor``, first in the engine's attach walk (native_backend._walk_registry ->
materialization.is_native_read), so the walk never completed and the engine's own built-in reads
failed. The derived source is typed ``derived``, whatever the engine.
"""

# Requirements: REQ-2251, REQ-1328

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from provisa.api import startup_seed
from provisa.core.models import DERIVED_SOURCE_ID, SourceType
from provisa.core.source_type_descriptor import descriptor

#: Engines named as no source type is, and one named as a source type is.
_ENGINES = ["postgres", "db2", "duckdb"]


class _Conn:
    def __init__(self, rows: dict[str, dict]) -> None:
        self._rows = rows

    async def upsert(self, table, values, **kwargs):
        if table.name == "sources":
            self._rows[values["id"]] = values

    async def execute_core(self, stmt):
        return SimpleNamespace(scalar=lambda: 0)

    @asynccontextmanager
    async def advisory_lock(self, key: int):
        yield self


class _Db:
    dialect = "postgresql"

    def __init__(self, rows: dict[str, dict]) -> None:
        self._rows = rows

    @asynccontextmanager
    async def acquire(self):
        yield _Conn(self._rows)


def _seeded_sources(monkeypatch, engine: str) -> dict[str, dict]:
    """The sources rows the boot seed writes on a federation engine named ``engine``."""
    rows: dict[str, dict] = {}

    async def _nothing(*args, **kwargs):
        return None

    for step in (
        "_seed_tag_param_values",
        "_seed_meta_domain",
        "_seed_ontology_domain",
        "_seed_ops_pg",
        "_seed_ops_domain",
        "_seed_catalog_client",
        "_ensure_ops_steward_grant",
        "_seed_meta_relationships",
    ):
        monkeypatch.setattr(startup_seed, step, _nothing)
    monkeypatch.setattr(startup_seed._source_repo, "remove_where", _nothing)
    monkeypatch.setattr(
        startup_seed,
        "state",
        SimpleNamespace(
            model_db=_Db(rows),
            federation_engine=SimpleNamespace(name=engine),
            org_id="default",
        ),
    )
    # A tenant org: the root org's registry view, which opens both control planes, is not seeded.
    asyncio.run(startup_seed._seed_built_in_sources("h", 5432, "d", "u", org_id="acme"))
    return rows


@pytest.mark.parametrize("engine", _ENGINES)
def test_every_seeded_source_is_typed_by_a_type_with_a_descriptor(monkeypatch, engine):
    rows = _seeded_sources(monkeypatch, engine)
    assert set(rows) == {"provisa-admin", "provisa-otel", DERIVED_SOURCE_ID}
    for source_id, row in rows.items():
        assert descriptor(row["type"]).name == row["type"], source_id


@pytest.mark.parametrize("engine", _ENGINES)
def test_the_derived_source_is_typed_derived_on_every_engine(monkeypatch, engine):
    assert _seeded_sources(monkeypatch, engine)[DERIVED_SOURCE_ID]["type"] == "derived"


def test_derived_is_a_source_type():
    assert SourceType("derived") is SourceType.derived


def test_a_derived_table_is_never_read_once_per_statement():
    from provisa.api.data.materialization import is_native_read

    table = {"source_id": DERIVED_SOURCE_ID, "schema_name": "views", "table_name": "v"}
    assert not is_native_read(table, {DERIVED_SOURCE_ID: "derived"}, SimpleNamespace())


@pytest.mark.parametrize("engine", _ENGINES)
def test_the_engine_attach_walk_completes_over_a_derived_table(monkeypatch, engine):
    """The stack the conformance server logged on the ``postgres`` engine: the walk asks
    is_native_read of every registered table, a derived one among them, with the source types the
    model holds -- the seeded rows' types."""
    from provisa.federation.native_backend import NativeEngineBackend

    types = {sid: row["type"] for sid, row in _seeded_sources(monkeypatch, engine).items()}
    backend = NativeEngineBackend(SimpleNamespace(name=engine))
    backend._runtime = SimpleNamespace(attach_source=lambda *a, **k: None)
    derived = {
        "id": 1,
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": "measures",
        "table_name": "orders_by_month",
        "columns": [],
    }
    state = SimpleNamespace(
        source_catalogs={},
        source_types=types,
        replica_routes=SimpleNamespace(kept_for_good=set()),
        foreign_regions={},
        tables=[derived],
        runtime_sources={},
        model_db=None,
    )
    assert backend._walk_registry(state, SimpleNamespace(sources=[], tables=[])) is True
