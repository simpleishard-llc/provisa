# Copyright (c) 2026 Kenneth Stott
# Canary: 92511268-7d03-47c8-b964-9c1b5154f470
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table the engine never attaches keeps no refusal of an earlier walk (REQ-1914).

A walk at startup runs before the schema build has published the source rows it may attach from,
so a source whose connection has a version is refused then (``attach_connection.MovedOn``) and its
tables recorded as not attached. A later walk, with the rows published, attaches the tables it
reads in place. One it never attaches -- an ingest table, which the engine does not read in place,
or a source it cannot reach at all -- kept the startup refusal: every statement reading it was
refused with "the connection of source ... has changed since this server read it", for good."""

# Requirements: REQ-1914

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.federation.attach_connection import Attaching, MovedOn, attaching
from provisa.federation.engine import UnreachableSource
from provisa.federation.native_backend import NativeEngineBackend

_CATALOG = "acme_pushed"
_KEY = (_CATALOG, "pushed", "org_default", "signup_events")


class _Engine:
    name = "duckdb"

    def __init__(self, reach: str) -> None:
        self._reach = reach

    def connector_for_source(self, source: Any) -> Any:
        if self._reach == "unreachable":
            raise UnreachableSource(self.name, source.type.value)
        return SimpleNamespace(reads_in_place=False)


class _Backend(NativeEngineBackend):
    def __init__(self, reach: str) -> None:
        super().__init__(_Engine(reach))
        self._runtime = True  # type: ignore[assignment]  # no runtime: nothing is attached

    def _new_runtime(self) -> Any:  # pragma: no cover
        raise NotImplementedError


def _source() -> SimpleNamespace:
    return SimpleNamespace(
        id="pushed",
        region=None,
        type=SimpleNamespace(value="ingest"),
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
        cache_ttl=None,
    )


def _state() -> SimpleNamespace:
    table = SimpleNamespace(
        source_id="pushed", schema_name="org_default", table_name="signup_events", region=None
    )
    return SimpleNamespace(
        source_catalogs={"pushed": _CATALOG},
        runtime_sources={},
        tables=[],
        config=SimpleNamespace(sources=[_source()], tables=[table]),
        replica_routes=SimpleNamespace(kept_for_good=frozenset()),
        foreign_regions={None: SimpleNamespace()},
        source_types={"pushed": "ingest"},
        model_db=None,
    )


def _refused(source_id: str) -> None:
    raise MovedOn(source_id)


def _walk(backend: _Backend, state: SimpleNamespace, refuse: Any) -> None:
    with attaching(Attaching(refuse, lambda _name: nullcontext())):
        with backend._walk_lock:
            backend._walk(state, state.config, only=None)


@pytest.mark.parametrize("reach", ["not_in_place", "unreachable"])
def test_a_table_never_attached_keeps_no_refusal_of_an_earlier_walk(reach):
    backend, state = _Backend(reach), _state()

    # The walk before the rows are published: the source is refused.
    _walk(backend, state, _refused)
    assert "has changed since this server read it" in backend._failed[_KEY]

    # The walk after: the source is not refused, and the engine never attaches the table.
    _walk(backend, state, lambda _sid: None)
    assert _KEY not in backend._failed
