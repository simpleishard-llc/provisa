# Copyright (c) 2026 Kenneth Stott
# Canary: b76d2693-8139-4105-8fdc-8be627b31105
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probes of the second review of perf/adapter-role-rate-limit at ebcc4e398b (REQ-369, REQ-371 as
amended, REQ-2404 as amended 2026-12-14: the hot path checks only state held in memory; a requests a
second limit may be approximate within one save; the shared store out of reach never lifts it).

These drive the real client path (``make_redis`` and its one-round-trip ``pipelined``) where the
first review's probes used an in-memory double."""

# Requirements: REQ-369, REQ-371, REQ-2404

from __future__ import annotations

import asyncio
import logging
import socket
import time
import uuid
from types import SimpleNamespace

import pytest

from tests.unit.test_rate_limiting import FakeRedis

pytestmark = pytest.mark.unit


def _key() -> str:
    """A bucket of its own: the embedded store is shared by the whole process."""
    return f"rl:req:probe-{uuid.uuid4().hex[:8]}:analyst"


def _embedded():
    from provisa.core.redis_factory import make_redis

    return make_redis(None, decode_responses=True)


# --- across workers, on the real client ------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_two_workers_on_the_real_client_hold_the_limit_within_one_save():
    """The answers of the real pipeline (zcard, zrange with scores) settle the count: the second
    worker learns the first's at its next save and refuses past the limit."""
    from provisa.api.rate_limit import RequestRates

    store, key = _embedded(), _key()
    one, two = RequestRates(store, tag="one"), RequestRates(store, tag="two")  # type: ignore[arg-type]
    assert [one.allow(key, 3, 1.0)[0] for _ in range(3)] == [True, True, True]
    await one.save()
    # A worker learns a bucket's count only once it counts in it: its first request is admitted
    # before its first save, the one-interval approximation REQ-2404 allows.
    assert two.allow(key, 3, 1.0)[0]
    await two.save()
    allowed, retry_after = two.allow(key, 3, 1.0)
    assert not allowed and 0.0 < retry_after <= 1.0


class _AnswerLost:
    """The shared store applies the round trip, but its answer never arrives (a timeout after the
    write): the next ``lose`` round trips."""

    def __init__(self, store, lose: int) -> None:
        self._store = store
        self.lose = lose

    async def pipelined(self, commands):
        answers = await self._store.pipelined(commands)
        if self.lose > 0:
            self.lose -= 1
            raise TimeoutError("the answer was lost")
        return answers


@pytest.mark.asyncio
async def test_probe_a_save_sent_again_after_a_lost_answer_counts_each_request_once():
    """A save the store applied but whose answer was lost is sent again under the same names: the
    store holds each request once, and the other worker admits up to the limit, no fewer."""
    from provisa.api.rate_limit import RequestRates

    store, key = _embedded(), _key()
    lossy = _AnswerLost(store, lose=1)
    one = RequestRates(lossy, tag="one")  # type: ignore[arg-type]
    two = RequestRates(store, tag="two")  # type: ignore[arg-type]
    assert [one.allow(key, 5, 1.0)[0] for _ in range(3)] == [True, True, True]
    with pytest.raises(TimeoutError):
        await one.save()
    await one.save()
    assert await store.zcard(key) == 3
    assert two.allow(key, 5, 1.0)[0]  # its first, before it has learned anything
    await two.save()
    # Three of one's and one of its own: room for the limit's fifth, and no more.
    assert two.allow(key, 5, 1.0)[0]
    assert not two.allow(key, 5, 1.0)[0]


@pytest.mark.asyncio
async def test_probe_one_bucket_the_store_refuses_leaves_the_rest_saved_and_its_own_count_limiting():
    """A bucket the store refuses (here a key of the wrong type) is named; every other bucket of the
    same round trip is saved; and the refused bucket still limits on this worker's own count."""
    from provisa.api.rate_limit import RatesNotSaved, RequestRates

    store, good, bad = _embedded(), _key(), _key()
    await store.set(bad, "not a sorted set")
    one = RequestRates(store, tag="one")  # type: ignore[arg-type]
    assert one.allow(good, 2, 1.0)[0]
    assert one.allow(bad, 1, 1.0)[0]
    with pytest.raises(RatesNotSaved) as refused:
        await one.save()
    assert set(refused.value.refused) == {bad}
    assert await store.zcard(good) == 1
    assert not one.allow(bad, 1, 1.0)[0]


# --- the save's bounds -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_a_save_to_a_store_that_never_answers_ends_within_its_timeout():
    """SAVE_TIMEOUT_S: the save never outlives a window's worth of silence from the store. A
    server that takes the connection and never answers ends the save, raised, within it."""
    from provisa.api.rate_limit import SAVE_TIMEOUT_S, build_request_rates

    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(64)
    try:
        port = silent.getsockname()[1]
        rates = build_request_rates(f"redis://127.0.0.1:{port}/0")
        assert rates.allow(_key(), 5, 1.0)[0]
        started = time.monotonic()
        with pytest.raises(Exception):  # noqa: B017 - any failure of the round trip
            await rates.save()
        took = time.monotonic() - started
    finally:
        silent.close()
    assert took <= SAVE_TIMEOUT_S + 0.5, f"the save took {took:.2f}s"


@pytest.mark.asyncio
async def test_probe_the_save_says_once_that_the_store_is_lost_and_once_that_it_is_back(caplog):
    """Out of reach for several saves, then back: one error, one recovery line, and the loop keeps
    going."""
    from provisa.api.rate_limit import RequestRates

    class _Out:
        def __init__(self, store: FakeRedis, fails: int) -> None:
            self._store, self.fails = store, fails

        async def pipelined(self, commands):
            if self.fails > 0:
                self.fails -= 1
                raise ConnectionError("the shared store is out of reach")
            return await self._store.pipelined(commands)

    out = _Out(FakeRedis(), fails=3)
    rates = RequestRates(out, tag="w")  # type: ignore[arg-type]
    assert rates.allow(_key(), 2, 1.0)[0]
    caplog.set_level(logging.WARNING, logger="provisa.api.rate_limit")
    keep = asyncio.create_task(rates.keep())
    try:
        await asyncio.sleep(1.1)
        assert not keep.done()
    finally:
        keep.cancel()
        with pytest.raises(asyncio.CancelledError):
            await keep
    lost = [r for r in caplog.records if "not saved to the shared store" in r.getMessage()]
    back = [r for r in caplog.records if "saved to the shared store again" in r.getMessage()]
    assert (len(lost), len(back)) == (1, 1), [r.getMessage() for r in caplog.records]


# --- the save's thread -----------------------------------------------------------------------------


def test_probe_a_config_loaded_after_boot_starts_one_save_and_its_stop_ends_the_thread(monkeypatch):
    """Each load starts the save when none runs, never a second beside it; stopped, its thread ends
    and the next load starts it again."""
    import provisa.core.redis_location as redis_location
    from provisa.api.app_loaders import apply_redis_settings

    monkeypatch.setattr(redis_location, "redis_url", lambda: None)
    state = SimpleNamespace(
        redis_url=None, rate_limiter=None, request_rates=None, _request_rates_task=None
    )
    apply_redis_settings(state)  # type: ignore[arg-type]
    first = state._request_rates_task
    assert first is not None and not first.done()
    apply_redis_settings(state)  # type: ignore[arg-type]
    assert state._request_rates_task is first
    first.cancel()
    assert first.join(5.0)
    assert first.done()
    apply_redis_settings(state)  # type: ignore[arg-type]
    second = state._request_rates_task
    try:
        assert second is not first and not second.done()
    finally:
        second.cancel()
        assert second.join(5.0)


# --- the limits a role may be given ----------------------------------------------------------------


@pytest.mark.parametrize("rps", [0, -1, 2**32])
def test_probe_a_limit_the_count_cannot_take_is_refused_by_name(rps):
    from pydantic import ValidationError

    from provisa.core.models import RoleRateLimit

    with pytest.raises(ValidationError, match="requests_per_second"):
        RoleRateLimit(requests_per_second=rps)


@pytest.mark.parametrize("rps", [1, 2**32 - 1])
def test_probe_every_limit_the_model_takes_is_one_the_count_takes(rps):
    from provisa._encoders.http_graphql import Rates

    from provisa.core.models import RoleRateLimit

    limit = RoleRateLimit(requests_per_second=rps).requests_per_second
    assert limit == rps
    assert Rates().allow(_key(), limit, 1.0) == (True, 0.0)
