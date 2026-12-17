# Copyright (c) 2026 Kenneth Stott
# Canary: 5ceb0ec4-600f-4ce3-a44b-f72425a4f831
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A native engine's dialect is looked up once for its backend, not on every statement: the
lookup (``source_registry.engine_dialect``) loads sqlglot's dialect modules each time it is asked,
which was a measured part of every PostgreSQL-engine request's own CPU."""

# Requirements: REQ-913

from __future__ import annotations

from types import SimpleNamespace

import pytest

import provisa.core.source_registry as source_registry
from provisa.federation.backend import EngineBackend

pytestmark = pytest.mark.unit


def test_the_dialect_is_looked_up_once_per_backend(monkeypatch) -> None:
    asked: list[str] = []
    real = source_registry.engine_dialect

    def counted(store: str) -> str | None:
        asked.append(store)
        return real(store)

    monkeypatch.setattr(source_registry, "engine_dialect", counted)
    backend = EngineBackend(SimpleNamespace(native_store="postgres", name="pg"))
    assert [backend.dialect for _ in range(3)] == ["postgres"] * 3
    assert asked == ["postgres"]


def test_an_engine_with_no_dialect_is_refused_each_time_by_name() -> None:
    backend = EngineBackend(SimpleNamespace(native_store="no-such-product", name="nope"))
    for _ in range(2):
        with pytest.raises(ValueError, match="no-such-product"):
            backend.dialect
