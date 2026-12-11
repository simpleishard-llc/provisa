# Copyright (c) 2026 Kenneth Stott
# Canary: 7fdd04f5-d4e8-4a9d-9ad4-0abca9941c60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The in-process connector harness leaves the deployment runtime's engine slot as it found it.

``state.federation_engine`` builds the shared engine when none is built
(``AppState._shared_engine_runtime``). The harness runs under ``PROVISA_ENGINE=trino``, so saving
its "previous engine" through that accessor built a Trino engine and put it back on teardown,
leaving every later module in the process on Trino. The slot is read raw: an empty slot stays
empty, and nothing is built."""

from __future__ import annotations

import pytest

import provisa.federation.engine as engine_mod
from provisa.api.app import state
from tests.integration.connector_source_harness import _bind_own_engine, _put_back_engine


@pytest.fixture
def runtime(monkeypatch):
    def _refuse_build(*_args, **_kwargs):
        raise AssertionError("the harness built an engine while saving the previous one")

    monkeypatch.setattr(engine_mod, "build_engine", _refuse_build)
    rt = state._default_runtime()
    monkeypatch.setattr(rt, "federation_engine", None)
    return rt


def test_an_empty_engine_slot_is_put_back_empty(runtime):
    own = object()

    prior = _bind_own_engine(state, own)

    assert prior is None
    assert runtime.federation_engine is own
    _put_back_engine(state, prior)
    assert runtime.federation_engine is None


def test_a_built_engine_is_put_back_as_the_same_object(runtime):
    earlier = object()
    runtime.federation_engine = earlier
    own = object()

    prior = _bind_own_engine(state, own)

    assert prior is earlier
    assert runtime.federation_engine is own
    _put_back_engine(state, prior)
    assert runtime.federation_engine is earlier
