# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e2f61-7c4d-4a19-9e05-6d1f2a7c8b34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probes of the review of perf/adapter-role-rate-limit (REQ-369, REQ-2404 as amended 2026-12-14:
the hot path checks only state held in memory; a requests a second limit may be approximate).

Each probe states what the requirement asks of a worker's count (``RequestRates`` and the compiled
``Rates`` both paths count in) and of the store the workers share."""

# Requirements: REQ-369, REQ-2404

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.unit.test_rate_limiting import FakeRedis

pytestmark = pytest.mark.unit

_KEY = "rl:req:acme:analyst"


class _Blip:
    """The shared store, out of reach for the next ``fails`` commands."""

    def __init__(self, store: FakeRedis, fails: int) -> None:
        self._store = store
        self.fails = fails

    def __getattr__(self, name: str):
        command = getattr(self._store, name)

        async def call(*args, **kwargs):
            if self.fails > 0:
                self.fails -= 1
                raise ConnectionError("the shared store is out of reach")
            return await command(*args, **kwargs)

        return call


# --- across workers --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_a_worker_learns_another_workers_count_at_its_next_save():
    """Within one save of each other, a role's requests on two workers are held to its limit."""
    from provisa.api.rate_limit import RequestRates

    store = FakeRedis()
    one, two = RequestRates(store, tag="one"), RequestRates(store, tag="two")
    assert [one.allow(_KEY, 3, 1.0)[0] for _ in range(3)] == [True, True, True]
    await one.save()
    # The second's first request of the bucket is admitted before it has learned anything: what
    # workers admit within one interval is the approximation the requirement allows.
    assert two.allow(_KEY, 3, 1.0)[0]
    await two.save()
    allowed, retry_after = two.allow(_KEY, 3, 1.0)
    assert not allowed and 0.0 < retry_after <= 1.0


@pytest.mark.asyncio
async def test_probe_requests_taken_by_a_save_that_failed_still_count_for_the_other_workers():
    """A save that the store refused took this worker's requests out of its unsaved list; they are
    still within the window. Once the store answers again and every worker has saved, the role's
    requests within the window are its limit, and no worker admits more."""
    from provisa.api.rate_limit import RequestRates

    store = FakeRedis()
    blip = _Blip(store, fails=0)
    one, two = RequestRates(blip, tag="one"), RequestRates(store, tag="two")  # type: ignore[arg-type]
    assert [one.allow(_KEY, 4, 1.0)[0] for _ in range(3)] == [True, True, True]
    blip.fails = 1
    with pytest.raises(ConnectionError):
        await one.save()
    assert two.allow(_KEY, 4, 1.0)[0]  # the limit's fourth
    # The store answers again; each worker saves, more than one interval after the requests.
    await one.save()
    await two.save()
    await one.save()
    assert not two.allow(_KEY, 4, 1.0)[0], store.zsets
    assert not one.allow(_KEY, 4, 1.0)[0], store.zsets


@pytest.mark.asyncio
async def test_probe_an_unreachable_store_leaves_each_worker_limiting_on_its_own_count(caplog):
    """The store out of reach never lifts the limit: the save keeps trying, says so, and the
    worker's own count still refuses past the limit."""
    from provisa.api.rate_limit import RequestRates

    blip = _Blip(FakeRedis(), fails=10**6)
    rates = RequestRates(blip, tag="w")  # type: ignore[arg-type]
    keep = asyncio.create_task(rates.keep())
    try:
        assert [rates.allow(_KEY, 2, 1.0)[0] for _ in range(3)] == [True, True, False]
        await asyncio.sleep(0.5)  # two saves failed meanwhile
        assert not keep.done()
        assert not rates.allow(_KEY, 2, 1.0)[0]
    finally:
        keep.cancel()
        with pytest.raises(asyncio.CancelledError):
            await keep
    assert "not saved to the shared store" in caplog.text


# --- one worker ------------------------------------------------------------------------------------


def test_probe_buckets_are_never_shared_across_orgs_or_roles():
    from provisa._encoders.http_graphql import Rates
    from provisa.api.middleware.rate_limit_middleware import bucket_of

    keys = {
        bucket_of("acme", "analyst"),
        bucket_of("beta", "analyst"),
        bucket_of("acme", "viewer"),
        bucket_of(None, "analyst"),
    }
    assert len(keys) == 4
    rates = Rates()
    assert rates.allow(bucket_of("acme", "analyst"), 1, 1.0)[0]
    for key in keys - {bucket_of("acme", "analyst")}:
        assert rates.allow(key, 1, 1.0)[0], key
    assert not rates.allow(bucket_of("acme", "analyst"), 1, 1.0)[0]


@pytest.mark.asyncio
async def test_probe_the_adapter_counts_a_kept_read_in_the_bucket_the_middleware_counts_it_in(
    monkeypatch,
):
    import provisa.api.app as app_module
    from provisa.api.http_graphql import _rate_of
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

    seen: list[tuple[str, int]] = []

    class _Seen:
        def allow(self, key, limit, window_s):
            seen.append((key, limit))
            return True, 0.0

    roles = {"analyst": {"rate_limit": {"requests_per_second": 7}}}
    state = SimpleNamespace(request_rates=_Seen(), roles=roles, platform_roles=roles)
    monkeypatch.setattr(app_module, "state", state)
    for org in ("acme", None):
        request_state = {"role": "analyst", "active_org_id": org}
        assert (
            await RateLimitMiddleware(app=None)._process({"type": "http", "state": request_state})
            is None
        )
        assert _rate_of(SimpleNamespace(scope={"state": request_state}), state) == seen[-1]


def test_probe_a_role_change_moves_the_number_every_kept_read_rests_on():
    """A kept read holds its role's bucket and limit; a change to the roles drops it."""
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core import model_epochs

    runtime = OrgRuntime(org_id="probe-org")
    runtime.served = True
    before = model_epochs.current()
    runtime.roles = {"analyst": {"rate_limit": {"requests_per_second": 3}}}
    assert model_epochs.current() != before


@pytest.mark.parametrize("rps", [-1, 0, 1, 2**32])
def test_probe_every_limit_a_role_may_be_given_is_one_the_count_takes(rps):
    """A ``requests_per_second`` the role model accepts is counted, not raised on: the middleware
    calls the count with it on every request of the role, and the adapter's plan is kept with it.
    A value the model refuses by name is never counted."""
    from pydantic import ValidationError

    from provisa._encoders.http_graphql import Rates
    from provisa.core.models import RoleRateLimit

    try:
        limit = RoleRateLimit(requests_per_second=rps).requests_per_second
    except ValidationError as refused:
        assert "requests_per_second" in str(refused)
        return
    assert limit == rps
    Rates().allow(_KEY, limit, 1.0)
