# Copyright (c) 2026 Kenneth Stott
# Canary: 8c64350e-a587-415b-824e-efb8a15414e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: a table refused once because its source had moved is not left refused when the
engine never attaches it.

The boot walk (``reconcile landed tables``) runs before the first build has published the source
rows it read: every source is past those rows then, and each table of it not yet attached is
refused with ``MovedOn``. The walk after the build attaches the ones the engine reads in place and
clears their refusal. A table whose source the engine does not read in place (a checker's history,
a profiler's results, an API source) was left with the boot's refusal, and every read of it was
answered "the connection of source ... has changed since this server read it" for the life of the
process (tests/integration/test_dq_scan_history_e2e.py, test_dataroom_demo.py,
test_hold_on_failing_checks_e2e.py on DuckDB)."""

# Requirements: REQ-1914

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.federation.attach_connection import Attaching, MovedOn
from provisa.federation.native_backend import NativeEngineBackend
from provisa.federation.replica_address import ReplicaRoutes

pytestmark = pytest.mark.unit

_KEY = ("acme_dq_hist", "dq-hist", "great_expectations", "orders_quality_dq_hist_dq")


class _Backend(NativeEngineBackend):
    """No runtime of its own: no attach is reached for a source the engine does not read in
    place."""

    def __init__(self, reach: Any) -> None:
        super().__init__(SimpleNamespace(name="duckdb", connector_for_source=reach))
        self._runtime = object()  # type: ignore[assignment]

    def _new_runtime(self) -> Any:  # pragma: no cover
        raise NotImplementedError


def _source() -> SimpleNamespace:
    return SimpleNamespace(
        id="dq-hist",
        region=None,
        type=SimpleNamespace(value="great_expectations"),
        host=None,
        port=None,
        database=None,
        username=None,
        password=None,
        base_url=None,
        path=None,
        max_live_concurrency=None,
        pool_max=10,
        download_from=None,
        mapping={},
        federation_hints={},
        replicate=None,
        load_protected=False,
        cache_ttl=3600,
    )


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        source_catalogs={"dq-hist": _KEY[0]},
        runtime_sources={},
        tables=[],
        config=SimpleNamespace(
            sources=[_source()],
            tables=[
                SimpleNamespace(
                    source_id="dq-hist",
                    schema_name=_KEY[2],
                    table_name=_KEY[3],
                    region=None,
                )
            ],
        ),
        replica_routes=ReplicaRoutes(floored={}, kept_for_good=frozenset()),
        foreign_regions={None: SimpleNamespace()},
        source_types={"dq-hist": "great_expectations"},
        model_db=None,
    )


def _walk(backend: _Backend, state: Any, monkeypatch, *, moved: bool, only=None) -> None:
    def _refuse(source_id: str) -> None:
        if moved:
            raise MovedOn(source_id)

    monkeypatch.setattr(
        "provisa.api.org_runtime.attaching_of",
        lambda _state: Attaching(_refuse, lambda _name: nullcontext()),
    )
    with backend._walk_lock:
        backend._walk_registry(state, state.config, only=only)


def test_a_table_the_engine_does_not_read_in_place_is_not_left_refused(monkeypatch):
    backend = _Backend(lambda _src: SimpleNamespace(reads_in_place=False))
    state = _state()

    _walk(backend, state, monkeypatch, moved=True)
    assert _KEY in backend._failed  # the boot walk, before the build's rows are published

    _walk(backend, state, monkeypatch, moved=False, only={_KEY})
    assert _KEY not in backend._failed
    assert _KEY not in backend._attached


def test_a_table_the_engine_cannot_reach_is_not_left_refused(monkeypatch):
    from provisa.federation.engine import UnreachableSource

    def _unreachable(_src: Any) -> Any:
        raise UnreachableSource("duckdb", "great_expectations")

    backend = _Backend(_unreachable)
    state = _state()

    _walk(backend, state, monkeypatch, moved=True)
    assert _KEY in backend._failed

    _walk(backend, state, monkeypatch, moved=False, only={_KEY})
    assert _KEY not in backend._failed


def test_a_table_still_refused_stays_refused(monkeypatch):
    backend = _Backend(lambda _src: SimpleNamespace(reads_in_place=False))
    state = _state()

    _walk(backend, state, monkeypatch, moved=True)
    _walk(backend, state, monkeypatch, moved=True, only={_KEY})
    assert "has changed since this server read it" in backend._failed[_KEY]


def test_a_table_kept_for_good_is_not_left_refused(monkeypatch):
    """A landed table that never expires is read only from its replica: the walk detaches it and
    never attaches it, so the boot's refusal of it does not hold either."""
    backend = _Backend(lambda _src: SimpleNamespace(reads_in_place=True))
    detached: list[Any] = []
    backend._runtime = SimpleNamespace(detach_source=detached.append)  # type: ignore[assignment]
    state = _state()

    _walk(backend, state, monkeypatch, moved=True)
    assert _KEY in backend._failed

    state.replica_routes = ReplicaRoutes(floored={}, kept_for_good=frozenset({_KEY[1:]}))
    _walk(backend, state, monkeypatch, moved=False, only={_KEY})
    assert _KEY not in backend._failed
    assert _KEY not in backend._attached
    assert [d.table_name for d in detached] == [_KEY[3]]
