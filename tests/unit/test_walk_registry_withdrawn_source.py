# Copyright (c) 2026 Kenneth Stott
# Canary: 7f3c1b8a-e2d4-4f9a-b5c6-8d0e2a4f6b1c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1921: _walk_registry skips sources not in source_catalogs (withdrawn sources).

store_config reads source_repo.list_all and table_repo.list_all, both of which include
withdrawn sources and their tables. reconcile_sources already removed a withdrawn source
from source_catalogs. If _walk_registry builds its `sources` dict from config.sources
without filtering, it calls _attach_tbl for a withdrawn source whose catalog entry is gone
and crashes with KeyError('src') at state.source_catalogs[src.id].

Reproduces: KeyError 'src' at native_backend.py:_attach_tbl via
  _rebuild_schemas_impl -> register_entity_tables -> entity_store -> mv_store_broker
  -> _runtime_for -> _attach_registered -> _walk_registry -> _attach_tbl.
"""

# Requirements: REQ-1921

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.federation.native_backend import NativeEngineBackend


class _TestBackend(NativeEngineBackend):
    """Minimal subclass: no real runtime; engine has no connectors."""

    def __init__(self) -> None:
        engine = SimpleNamespace(name="test-engine")
        super().__init__(engine)
        # Non-None so _attach_registered does not short-circuit before the walk.
        self._runtime = True  # type: ignore[assignment]

    def _new_runtime(self) -> Any:  # pragma: no cover
        raise NotImplementedError("not used in this test")


def _withdrawn_source() -> SimpleNamespace:
    """A source object as config.sources holds it, with the same attribute shape as a config
    Source — including fields that _attach_tbl reads before crashing on source_catalogs."""
    return SimpleNamespace(
        id="src",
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
        download_from=None,
        mapping={},
        federation_hints={},
        replicate=None,
        load_protected=False,
        cache_ttl=None,
    )


def _config_table(source_id: str) -> SimpleNamespace:
    """A table row as config.tables holds it."""
    return SimpleNamespace(
        source_id=source_id,
        schema_name="public",
        table_name="orders",
        region=None,  # builds_here(None) is True — this process reads the table
    )


def _state_with_withdrawn_source() -> SimpleNamespace:
    """A state whose config.sources has 'src' but source_catalogs does not (withdrawn):
    the state _rebuild_schemas publishes after withdrawSource marks 'src' withdrawn in the
    DB and reconcile_sources pops its catalog entry."""
    return SimpleNamespace(
        # 'src' was withdrawn: reconcile_sources popped it from source_catalogs.
        source_catalogs={},
        runtime_sources={},
        tables=[],
        config=SimpleNamespace(
            # store_config reads list_all — includes withdrawn sources and their tables.
            sources=[_withdrawn_source()],
            tables=[_config_table("src")],
        ),
        replica_routes=SimpleNamespace(kept_for_good=frozenset()),
        foreign_regions={None: SimpleNamespace()},
        source_types={},
        model_db=None,
    )


def test_a_withdrawn_source_in_config_tables_is_not_attached():
    """REQ-1921: config.sources and config.tables may carry a withdrawn source/table because
    store_config reads list_all.  _walk_registry must not call _attach_tbl for it once
    reconcile_sources has removed it from source_catalogs (KeyError 'src' before fix)."""
    backend = _TestBackend()
    state = _state_with_withdrawn_source()

    # Must not raise — in particular, must not raise KeyError('src') from
    # state.source_catalogs[src.id] inside _attach_tbl.
    with backend._walk_lock:
        backend._walk_registry(state, state.config)


def test_a_production_source_in_source_catalogs_is_not_filtered_out():
    """A source in both config.sources and source_catalogs is NOT skipped: the guard only
    removes sources whose catalog entry is absent (withdrawn), leaving production sources
    reachable by _attach_tbl."""
    backend = _TestBackend()
    state = _state_with_withdrawn_source()
    # Restore 'src' to production: add its catalog entry back.
    state.source_catalogs["src"] = "acme_src"
    state.source_types["src"] = "postgresql"

    # With the catalog present, _attach_tbl IS reached.  It will fail when trying to look up
    # the connector because this test has no real engine — but it must NOT fail with KeyError
    # (which would mean the source was incorrectly filtered out).
    with pytest.raises(Exception) as exc_info:
        with backend._walk_lock:
            backend._walk_registry(state, state.config)

    assert not isinstance(exc_info.value, KeyError), (
        "a source in source_catalogs must reach _attach_tbl, not be filtered by the guard"
    )
