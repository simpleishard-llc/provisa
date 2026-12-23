# Copyright (c) 2026 Kenneth Stott
# Canary: dad323fe-dd0c-4f52-b8f9-78beb986f9fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Unit tests for rate limiting (REQ-369–371). Redis is faked in-memory."""

from __future__ import annotations

import pytest

from provisa.api.rate_limit import (
    NoopRateLimiter,
    RedisRateLimiter,
    build_rate_limiter,
)


class FakeRedis:
    """Minimal in-memory async stand-in for the Redis commands the limiter uses."""

    def __init__(self) -> None:
        self.zsets: dict[str, dict[str, float]] = {}
        self.kv: dict[str, int] = {}

    async def zremrangebyscore(self, key, mn, mx):
        z = self.zsets.get(key, {})
        gone = [m for m, s in list(z.items()) if mn <= s <= mx]
        for m in gone:
            del z[m]
        return len(gone)

    async def zcard(self, key):
        return len(self.zsets.get(key, {}))

    async def zrange(self, key, start, end, *, withscores=False):
        items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: kv[1])
        sliced = items[start : (end + 1 if end >= 0 else None)]
        return sliced if withscores else [m for m, _ in sliced]

    async def zadd(self, key, mapping):
        self.zsets.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def expire(self, key, seconds):
        return True

    async def incr(self, key):
        self.kv[key] = self.kv.get(key, 0) + 1
        return self.kv[key]

    async def decr(self, key):
        self.kv[key] = self.kv.get(key, 0) - 1
        return self.kv[key]

    async def set(self, key, value):
        self.kv[key] = int(value)
        return True

    async def zrem(self, key, *members):
        z = self.zsets.get(key, {})
        return sum(z.pop(m, None) is not None for m in members)

    async def pipelined(self, commands):
        """Each command in turn, as one round trip gives them: its answer, or the error it raised."""
        answers = []
        for name, args, kwargs in commands:
            try:
                answers.append(await getattr(self, name)(*args, **kwargs))
            except (
                Exception
            ) as refused:  # the server's error for that command, as redis-py gives it
                answers.append(refused)
        return answers


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class TestNoopLimiter:
    @pytest.mark.asyncio
    async def test_allows_everything(self):
        lim = NoopRateLimiter()
        assert await lim.allow("k", 1, 1.0) == (True, 0.0)
        assert await lim.acquire("k", 1) is True
        assert await lim.release("k") is None

    def test_build_without_redis_uses_fakeredis(self):  # REQ-829
        # With no URL the limiter runs on embedded fakeredis (same code path as
        # production Redis), not a no-op — desktop exercises real rate limiting.
        assert isinstance(build_rate_limiter(None), RedisRateLimiter)
        assert isinstance(build_rate_limiter(""), RedisRateLimiter)


class TestSlidingWindow:
    @pytest.mark.asyncio
    async def test_allows_up_to_limit_then_rejects(self):
        clock = _Clock()
        lim = RedisRateLimiter(FakeRedis(), now=clock)
        assert (await lim.allow("k", 2, 1.0))[0] is True
        assert (await lim.allow("k", 2, 1.0))[0] is True
        allowed, retry_after = await lim.allow("k", 2, 1.0)
        assert allowed is False
        assert retry_after > 0

    @pytest.mark.asyncio
    async def test_window_slides(self):
        clock = _Clock()
        lim = RedisRateLimiter(FakeRedis(), now=clock)
        await lim.allow("k", 1, 1.0)
        assert (await lim.allow("k", 1, 1.0))[0] is False
        clock.t += 1.5  # advance past the window
        assert (await lim.allow("k", 1, 1.0))[0] is True

    @pytest.mark.asyncio
    async def test_zero_limit_is_unlimited(self):
        lim = RedisRateLimiter(FakeRedis())
        assert (await lim.allow("k", 0, 1.0))[0] is True


class TestConcurrencyGauge:
    @pytest.mark.asyncio
    async def test_acquire_up_to_limit(self):
        lim = RedisRateLimiter(FakeRedis())
        assert await lim.acquire("c", 2) is True
        assert await lim.acquire("c", 2) is True
        assert await lim.acquire("c", 2) is False  # over

    @pytest.mark.asyncio
    async def test_release_frees_a_slot(self):
        r = FakeRedis()
        lim = RedisRateLimiter(r)
        await lim.acquire("c", 1)
        assert await lim.acquire("c", 1) is False
        await lim.release("c")
        assert await lim.acquire("c", 1) is True

    @pytest.mark.asyncio
    async def test_release_never_goes_negative(self):
        r = FakeRedis()
        lim = RedisRateLimiter(r)
        await lim.release("c")
        assert r.kv["c"] == 0


class _Admits:
    """Admits every request, as a worker's count does under the limit."""

    def allow(self, key, limit, window_s):
        return True, 0.0


class TestMiddleware:
    @pytest.mark.asyncio
    async def test_returns_429_when_over_limit(self, monkeypatch):
        from types import SimpleNamespace

        import provisa.api.app as app_module
        from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

        class _OverLimiter:
            def allow(self, key, limit, window_s):
                return False, 2.0

        fake_state = SimpleNamespace(
            request_rates=_OverLimiter(),
            roles={"analyst": {"rate_limit": {"requests_per_second": 1}}},
        )
        monkeypatch.setattr(app_module, "state", fake_state)

        mw = RateLimitMiddleware(app=lambda *a, **k: None)
        scope = {"type": "http", "state": {"role": "analyst", "active_org_id": "default"}}

        resp = await mw._process(scope)
        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "2"

    @pytest.mark.asyncio
    async def test_passes_through_when_no_limit(self, monkeypatch):
        from types import SimpleNamespace

        import provisa.api.app as app_module
        from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

        fake_state = SimpleNamespace(request_rates=_Admits(), roles={"analyst": {}})
        monkeypatch.setattr(app_module, "state", fake_state)

        mw = RateLimitMiddleware(app=lambda *a, **k: None)
        scope = {"type": "http", "state": {"role": "analyst", "active_org_id": "default"}}

        resp = await mw._process(scope)
        assert resp is None  # pass-through: __call__ falls through to self.app

    @pytest.mark.asyncio
    async def test_unknown_role_denied_when_roles_configured(self, monkeypatch):
        # A populated registry still rejects a role it does not know — never silent-unlimited.
        from types import SimpleNamespace

        import provisa.api.app as app_module
        from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

        fake_state = SimpleNamespace(request_rates=_Admits(), roles={"analyst": {}})
        monkeypatch.setattr(app_module, "state", fake_state)

        mw = RateLimitMiddleware(app=lambda *a, **k: None)
        scope = {"type": "http", "state": {"role": "admin", "active_org_id": "default"}}

        resp = await mw._process(scope)
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_empty_roles_registry_passes_through(self, monkeypatch):
        # Configless / unsecured native boot: no roles loaded. The unsecured default role must not
        # be rejected as "unknown" — that walled off the whole app (incl. /auth/me + setup flow).
        from types import SimpleNamespace

        import provisa.api.app as app_module
        from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

        fake_state = SimpleNamespace(request_rates=_Admits(), roles={})
        monkeypatch.setattr(app_module, "state", fake_state)

        mw = RateLimitMiddleware(app=lambda *a, **k: None)
        scope = {"type": "http", "state": {"role": "admin", "active_org_id": "default"}}

        resp = await mw._process(scope)
        assert resp is None  # pass-through: __call__ falls through to self.app


# --- the plane a request acts on (REQ-1266, REQ-1327) --------------------------------------------


@pytest.fixture
def two_planes(monkeypatch):
    """The deployment org 'root' holds the platform roles; tenant org 'acme' holds its own."""
    from provisa.api.app import AppState
    from provisa.api.org_runtime import OrgRuntime

    state = AppState()
    state.org_id = "root"
    root = state.org_registry.get("root")
    assert root is not None
    root.roles = {"platform_admin": {"id": "platform_admin"}}
    acme = OrgRuntime(org_id="acme")
    acme.roles = {"analyst": {"id": "analyst", "rate_limit": {"requests_per_second": 1}}}
    state.org_registry.set("acme", acme)
    monkeypatch.setattr("provisa.api.app.state", state)
    return state


class _Seen:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def allow(self, key, limit, window_s):
        self.keys.append(key)
        return True, 0.0


@pytest.mark.unbound
@pytest.mark.asyncio
async def test_a_request_acting_in_no_org_is_judged_on_the_platform_plane(two_planes):
    """No org named (or none held): nothing is bound, and the role is a platform role. Reading the
    tenant registry here refused every such request with a 500."""
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware

    two_planes.request_rates = _Admits()
    mw = RateLimitMiddleware(app=lambda *a, **k: None)
    ok = {"type": "http", "state": {"role": "platform_admin", "active_org_id": None}}
    assert await mw._process(ok) is None
    # A tenant's role is not a platform role.
    other = {"type": "http", "state": {"role": "analyst", "active_org_id": None}}
    assert (await mw._process(other)).status_code == 403


@pytest.mark.unbound
@pytest.mark.asyncio
async def test_a_request_acting_in_an_org_is_judged_by_that_orgs_roles(two_planes):
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware
    from provisa.core.request_context import reset_current_org, set_current_org

    seen = _Seen()
    two_planes.request_rates = seen
    mw = RateLimitMiddleware(app=lambda *a, **k: None)
    token = set_current_org("acme")  # as the org-routing middleware binds it
    try:
        assert (
            await mw._process(
                {"type": "http", "state": {"role": "analyst", "active_org_id": "acme"}}
            )
            is None
        )
        denied = await mw._process(
            {"type": "http", "state": {"role": "platform_admin", "active_org_id": "acme"}}
        )
    finally:
        reset_current_org(token)
    assert seen.keys == ["rl:req:acme:analyst"]  # acme's limit, in acme's bucket
    assert denied.status_code == 403  # a platform role is not one of acme's


class _OnePerBucket:
    """Admits one request per bucket, then refuses: a limit of one, held per key."""

    def __init__(self) -> None:
        self.spent: set[str] = set()

    def allow(self, key, limit, window_s):
        if key in self.spent:
            return False, 1.0
        self.spent.add(key)
        return True, 0.0


@pytest.mark.unbound
@pytest.mark.asyncio
async def test_one_orgs_role_cannot_spend_another_orgs_limit(two_planes):
    """Two orgs each define 'analyst' with a limit of one request. acme's analyst spending its
    limit leaves beta's analyst its own; the platform plane's buckets are apart from both."""
    from provisa.api.middleware.rate_limit_middleware import RateLimitMiddleware
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core.request_context import reset_current_org, set_current_org

    beta = OrgRuntime(org_id="beta")
    beta.roles = {"analyst": {"id": "analyst", "rate_limit": {"requests_per_second": 1}}}
    two_planes.org_registry.set("beta", beta)
    root = two_planes.org_registry.get("root")
    assert root is not None
    root.roles = {"analyst": {"id": "analyst", "rate_limit": {"requests_per_second": 1}}}
    limiter = _OnePerBucket()
    two_planes.request_rates = limiter
    mw = RateLimitMiddleware(app=lambda *a, **k: None)

    async def _as(org: str | None):
        scope = {"type": "http", "state": {"role": "analyst", "active_org_id": org}}
        if org is None:
            return await mw._process(scope)
        token = set_current_org(org)
        try:
            return await mw._process(scope)
        finally:
            reset_current_org(token)

    assert await _as("acme") is None
    assert (await _as("acme")).status_code == 429  # acme's analyst has spent acme's limit
    assert await _as("beta") is None  # beta's analyst still has its own
    assert await _as(None) is None  # and the platform plane its own
    assert limiter.spent == {
        "rl:req:acme:analyst",
        "rl:req:beta:analyst",
        "rl:platform:req:analyst",
    }


# --- a role's requests a second, counted in memory (REQ-2404) -------------------------------------


@pytest.mark.asyncio
async def test_a_workers_count_is_in_memory_and_learns_the_others_from_the_store():
    """A request is admitted or refused by the worker's own count, with nothing asked of the store;
    a save gives the store what was admitted and brings back what every worker admitted."""
    from provisa.api.rate_limit import RequestRates

    store = FakeRedis()
    one, two = RequestRates(store, tag="one"), RequestRates(store, tag="two")
    assert one.allow("rl:req:acme:analyst", 3, 1.0) == (True, 0.0)
    assert one.allow("rl:req:acme:analyst", 3, 1.0) == (True, 0.0)
    assert store.zsets == {}
    assert two.allow("rl:req:acme:analyst", 3, 1.0) == (True, 0.0)
    await one.save()
    await two.save()
    assert len(store.zsets["rl:req:acme:analyst"]) == 3
    # The first saved before the second had: it learns the second's at its next save.
    await one.save()
    for worker in (one, two):
        allowed, retry_after = worker.allow("rl:req:acme:analyst", 3, 1.0)
        assert not allowed and 0.0 < retry_after <= 1.0
    # Another org's role has its own.
    assert two.allow("rl:req:beta:analyst", 3, 1.0) == (True, 0.0)


@pytest.mark.asyncio
async def test_one_workers_count_is_exact():
    """The middleware and the adapter count in it alike (test_http_graphql_role_rate_limit)."""
    from provisa.api.rate_limit import RequestRates

    rates = RequestRates(FakeRedis(), tag="w")
    assert [rates.allow("k", 2, 1.0)[0] for _ in range(3)] == [True, True, False]


# --- review of perf/adapter-role-rate-limit (REQ-2404) ---------------------------------------------


class _Trips(FakeRedis):
    """Counts the round trips the store is asked for: a command sent on its own is one."""

    def __init__(self) -> None:
        super().__init__()
        self.trips = 0
        self._inside = False

    async def pipelined(self, commands):
        self.trips += 1
        self._inside = True
        try:
            return await super().pipelined(commands)
        finally:
            self._inside = False


def _counted(name: str):
    async def command(self, *args, **kwargs):
        if not self._inside:
            self.trips += 1
        return await getattr(FakeRedis, name)(self, *args, **kwargs)

    return command


for _name in ("zadd", "zrem", "zcard", "zrange", "zremrangebyscore", "expire"):
    setattr(_Trips, _name, _counted(_name))


@pytest.mark.asyncio
async def test_a_save_is_one_round_trip_for_every_bucket():
    from provisa.api.rate_limit import RequestRates

    store = _Trips()
    rates = RequestRates(store, tag="w")
    for org in ("acme", "beta", "gamma"):
        assert rates.allow(f"rl:req:{org}:analyst", 3, 1.0)[0]
    store.trips = 0
    await rates.save()
    assert store.trips == 1
    assert sorted(store.zsets) == [
        "rl:req:acme:analyst",
        "rl:req:beta:analyst",
        "rl:req:gamma:analyst",
    ]


class _OneKeyRefused(FakeRedis):
    """The store refuses every command on one key (a key of another type, say)."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self.refused = refused

    async def zadd(self, key, mapping):
        if key == self.refused:
            raise RuntimeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return await super().zadd(key, mapping)


@pytest.mark.asyncio
async def test_one_buckets_refused_save_leaves_the_others_saved_and_loses_none_of_its_own():
    from provisa.api.rate_limit import RatesNotSaved, RequestRates

    store = _OneKeyRefused("rl:req:acme:analyst")
    rates = RequestRates(store, tag="w")
    for key in ("rl:req:acme:analyst", "rl:req:beta:analyst"):
        assert rates.allow(key, 3, 1.0)[0]
    with pytest.raises(RatesNotSaved, match="rl:req:acme:analyst"):
        await rates.save()
    assert list(store.zsets) == ["rl:req:beta:analyst"]
    # The store takes the key again: what it refused is given to it at the next save.
    store.refused = ""
    await rates.save()
    assert len(store.zsets["rl:req:acme:analyst"]) == 1
    assert len(store.zsets["rl:req:beta:analyst"]) == 1


@pytest.mark.asyncio
async def test_a_store_out_of_reach_is_said_once_for_each_time_it_is_lost(caplog):
    import asyncio
    import logging

    from provisa.api import rate_limit
    from provisa.api.rate_limit import RequestRates

    class _Out(FakeRedis):
        out = True

        async def pipelined(self, commands):
            if self.out:
                raise ConnectionError("the shared store is out of reach")
            return await super().pipelined(commands)

    store = _Out()
    rates = RequestRates(store, tag="w")
    rates.allow("k", 2, 1.0)
    caplog.set_level(logging.WARNING, logger=rate_limit.__name__)
    keep = asyncio.create_task(rates.keep())
    try:
        await asyncio.sleep(rate_limit.SAVE_S * 5.5)  # five saves failed
        lost = [r for r in caplog.records if "not saved to the shared store" in r.getMessage()]
        assert len(lost) == 1
        store.out = False
        # The first request is out of its window by now: the store has nothing of it to hold.
        rates.allow("k", 2, 1.0)
        await asyncio.sleep(rate_limit.SAVE_S * 2.5)
        assert "saved to the shared store again" in caplog.text
        assert "k" in store.zsets
    finally:
        keep.cancel()
        with pytest.raises(asyncio.CancelledError):
            await keep


def test_the_save_waits_on_a_silent_store_no_longer_than_its_timeout_and_stops_at_shutdown():
    """A Redis that takes the connection and never answers holds the save no longer than
    SAVE_TIMEOUT_S, so the shutdown's cancel stops the save's thread."""
    import socket
    import time

    from provisa.api import rate_limit
    from provisa.core.connection_loop import spawn_long_lived

    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(16)  # connections are taken by the kernel and never read or answered
    try:
        rates = rate_limit.build_request_rates(f"redis://127.0.0.1:{silent.getsockname()[1]}")
        rates.allow("k", 2, 1.0)
        handle = spawn_long_lived(rates.keep(), name="request-rates-test")
        time.sleep(rate_limit.SAVE_S * 2)  # the first save is waiting on the store
        handle.cancel()
        assert handle.join(rate_limit.SAVE_TIMEOUT_S + 3)
    finally:
        silent.close()


def test_a_count_built_after_boot_is_saved_as_the_boots_is(monkeypatch):
    """A worker that booted with no config builds its count on the first load after boot (the
    setup flow's, a settings upload's: both load through app_loaders.apply_redis_settings), and
    that count is saved to the shared store from then on."""
    import time
    from types import SimpleNamespace

    from provisa.api import app_loaders, rate_limit
    from provisa.api.rate_limit import RequestRates
    from provisa.core import redis_location

    store = FakeRedis()
    monkeypatch.setattr(redis_location, "redis_url", lambda: None)
    monkeypatch.setattr(rate_limit, "build_request_rates", lambda url: RequestRates(store, tag="w"))
    state = SimpleNamespace(
        redis_url=None, rate_limiter=None, request_rates=None, _request_rates_task=None
    )
    app_loaders.apply_redis_settings(state)
    try:
        assert state.request_rates.allow("rl:req:acme:analyst", 3, 1.0)[0]
        deadline = time.monotonic() + 3
        while "rl:req:acme:analyst" not in store.zsets and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "rl:req:acme:analyst" in store.zsets
        # A second load is not a second save.
        task = state._request_rates_task
        app_loaders.apply_redis_settings(state)
        assert state._request_rates_task is task
    finally:
        if state._request_rates_task is not None:
            state._request_rates_task.cancel()
            assert state._request_rates_task.join(5)
