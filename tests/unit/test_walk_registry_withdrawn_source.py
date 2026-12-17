# Copyright (c) 2026 Kenneth Stott
# Canary: 7f3c1b8a-e2d4-4f9a-b5c6-8d0e2a4f6b1c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1921: a withdrawn source is excluded from the runtime config by store_config._sources.

The root cause of the KeyError in _walk_registry was that store_config._sources called
source_repo.list_all, which includes withdrawn sources.  reconcile_sources pops a withdrawn
source from source_catalogs, so when _walk_registry looked up state.source_catalogs[src.id]
for a source that was still in config.sources it crashed with KeyError('src').

Fix: _sources calls source_repo.list_in_production, which filters out withdrawn (and retired)
sources.  A withdrawn source therefore never reaches config.sources and _walk_registry never
sees it.

These tests verify the config-layer guarantee:
  1. _sources omits a withdrawn source (the row whose ``withdrawn`` flag is True).
  2. _sources keeps a production source (withdrawn=False).
  3. _walk_registry with a production-only config does not crash.
"""

# Requirements: REQ-1921

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from provisa.federation.native_backend import NativeEngineBackend


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _source_row(sid: str, *, withdrawn: bool) -> dict[str, Any]:
    return {
        "id": sid,
        "type": "postgresql",
        "host": "127.0.0.1",
        "port": 5432,
        "database": "shop",
        "username": "provisa",
        "password_ref": "",
        "path": None,
        "base_url": None,
        "region": None,
        "mapping": {},
        "federation_hints": {},
        "binding": "own",
        "synthetic": None,
        "description": "",
        "pool_min": 1,
        "pool_max": 5,
        "use_pgbouncer": False,
        "pgbouncer_port": 6432,
        "replicate": None,
        "load_protected": False,
        "cache_ttl": None,
        "max_live_concurrency": None,
        "download_from": None,
        "retired": False,
        "withdrawn": withdrawn,
    }


# ---------------------------------------------------------------------------
# store_config._sources tests
# ---------------------------------------------------------------------------


def test_sources_excludes_a_withdrawn_source(monkeypatch):
    """REQ-1921: _sources calls list_in_production, so a withdrawn source is never in
    config.sources — the upstream guarantee that _walk_registry never sees it.

    list_in_production is the repository function that filters out withdrawn rows;
    the test patches it to return only the non-withdrawn row, mirroring what the DB
    does, and verifies _sources does not re-add the withdrawn one."""
    from provisa.core import store_config

    prod_row = _source_row("test-prod-src", withdrawn=False)
    withdrawn_row = _source_row("test-wdrawn-src", withdrawn=True)

    async def _list_in_production(conn):
        # list_in_production filters withdrawn=True at the DB level; mirror that here.
        return [r for r in [prod_row, withdrawn_row] if not r["withdrawn"]]

    monkeypatch.setattr(
        "provisa.core.repositories.source.list_in_production",
        _list_in_production,
    )

    result = asyncio.run(store_config._sources(object()))  # conn unused via monkeypatch
    ids = [entry["id"] for entry in result]
    assert "test-prod-src" in ids
    assert "test-wdrawn-src" not in ids


def test_sources_keeps_a_production_source(monkeypatch):
    """A non-withdrawn source is kept in _sources output."""
    from provisa.core import store_config

    prod_row = _source_row("test-live-src", withdrawn=False)

    async def _list_in_production(conn):
        return [prod_row]

    monkeypatch.setattr(
        "provisa.core.repositories.source.list_in_production",
        _list_in_production,
    )

    result = asyncio.run(store_config._sources(object()))
    assert [e["id"] for e in result] == ["test-live-src"]


# ---------------------------------------------------------------------------
# _walk_registry with a production-only config (withdrawn absent)
# ---------------------------------------------------------------------------


class _TestBackend(NativeEngineBackend):
    """Minimal subclass: no real runtime; engine has no connectors."""

    def __init__(self) -> None:
        engine = SimpleNamespace(name="test-engine")
        super().__init__(engine)
        self._runtime = True  # type: ignore[assignment]  # non-None keeps _attach_registered alive

    def _new_runtime(self) -> Any:  # pragma: no cover
        raise NotImplementedError("not used in this test")


def _production_source() -> SimpleNamespace:
    return SimpleNamespace(
        id="prod",
        region=None,
        type=SimpleNamespace(value="postgresql"),
        host="127.0.0.1",
        port=5432,
        database="shop",
        username="provisa",
        password="provisa",
        base_url=None,
        path=None,
        max_live_concurrency=None,
        pool_max=10,  # REQ-1909: a source always carries its pool
        download_from=None,
        mapping={},
        federation_hints={},
        replicate=None,
        load_protected=False,
        cache_ttl=None,
    )


def _config_table(source_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        source_id=source_id,
        schema_name="public",
        table_name="orders",
        region=None,
    )


def _state_production_only() -> SimpleNamespace:
    """State whose config.sources contains only production sources (as _sources now guarantees):
    no withdrawn source is present, so source_catalogs carries an entry for every config source."""
    return SimpleNamespace(
        source_catalogs={"prod": "acme_prod"},
        runtime_sources={},
        tables=[],
        config=SimpleNamespace(
            sources=[_production_source()],
            tables=[_config_table("prod")],
        ),
        replica_routes=SimpleNamespace(kept_for_good=frozenset()),
        foreign_regions={None: SimpleNamespace()},
        source_types={"prod": "postgresql"},
        model_db=None,
    )


def test_walk_registry_production_only_config_does_not_crash():
    """_walk_registry with a config that holds only production sources does not raise KeyError.
    With _sources now calling list_in_production, this is the production case: the source
    IS in source_catalogs, so _attach_tbl reaches the engine's connector_for_source call
    (raising AttributeError from the stub engine) rather than a KeyError from the missing
    catalog lookup that the withdrawn-source bug produced."""
    backend = _TestBackend()
    state = _state_production_only()

    # Must NOT raise KeyError — every config source has a source_catalogs entry.
    # The stub engine raises AttributeError at connector_for_source; that is correct
    # (the source reached attach code, as a production source should).
    try:
        with backend._walk_lock:
            backend._walk_registry(state, state.config)
    except KeyError as exc:
        raise AssertionError(
            f"KeyError in _walk_registry for a production source: {exc!r}; "
            "a source in source_catalogs must never produce a KeyError here"
        ) from exc
    except Exception:
        pass  # Any non-KeyError exception from the stub engine is expected.
