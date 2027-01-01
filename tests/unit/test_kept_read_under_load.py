# Copyright (c) 2026 Kenneth Stott
# Canary: 44badf53-5e4c-47af-a1d6-aa2b299199c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a kept read stays the compiled adapter's while its source is busy, and a request the
adapter leaves to Python is counted with why."""

from __future__ import annotations

import collections
import concurrent.futures
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from provisa.api import http_graphql
from provisa.core import model_epochs
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    _launched,
    _locked,
    _signed_in,
    _state,
    _until,
    _watcher,
    postgres,  # noqa: F401 -- the fixture the servers stand on
)
from tests.unit.test_http_sql_adapter import _SETUP, _TABLES, _ask, _kept, _stays_kept

_READ = "SELECT id, region FROM sales.orders ORDER BY id"
_OTHER = "SELECT id FROM sales.parcels ORDER BY id"


@pytest.fixture
def server(postgres):  # noqa: F811
    """A server of the test's own: each of its sources has the one connection it was opened with."""
    with _launched(postgres, "provisa_kept_busy", setup=_SETUP, tables=_TABLES) as boot:
        yield boot


def _passed(boot: WorkerBoot, before: dict[str, int]) -> dict[str, int]:
    """The requests left to Python since ``before``, by why."""
    now = collections.Counter(_state(boot)["passed"])
    now.subtract(before)
    return {why: times for why, times in now.items() if times}


def test_a_kept_read_is_the_adapters_while_every_open_connection_is_out(server):
    """One more is opened for it meanwhile, as for a read of Python's."""
    rows = _kept(server, _READ)
    with concurrent.futures.ThreadPoolExecutor(1) as python, _locked(server, "parcels") as waiting:
        holding = python.submit(_ask, server, _OTHER, **_PYTHONS)
        _until(lambda: waiting() == 1)
        before = _state(server)
        assert _ask(server, _READ) == rows
        assert _passed(server, before["passed"]) == {}
        assert _state(server)["served"] == before["served"] + 1
    assert holding.result().status == 200


def _connectable(boot: WorkerBoot, connectable: bool) -> None:
    """Whether the server's database takes new connections; those open stay."""
    name = sa.make_url(boot.url).database
    other = sa.create_engine(sa.make_url(boot.url).set(database="postgres"))
    with other.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
        conn.execute(sa.text(f'ALTER DATABASE "{name}" ALLOW_CONNECTIONS {connectable}'))
    other.dispose()


def test_a_kept_read_no_connection_can_be_opened_for_raises_what_pythons_does(server):
    """Once: its wait is not begun again by Python."""
    rows = _kept(server, _READ)
    with concurrent.futures.ThreadPoolExecutor(1) as python, _locked(server, "parcels") as waiting:
        holding = python.submit(_ask, server, _OTHER, **_PYTHONS)
        _until(lambda: waiting() == 1)
        _connectable(server, False)
        try:
            before = _state(server)["passed"]
            began = time.monotonic()
            kept = _ask(server, _READ)
            assert 9 < time.monotonic() - began < 15
            assert _passed(server, before) == {}
            pythons = _ask(server, _READ, **_PYTHONS)
        finally:
            _connectable(server, True)
    assert b"get a connection" in kept.body
    assert kept == pythons
    assert holding.result().status == 200
    assert _ask(server, _READ) == rows


def test_every_request_the_adapter_leaves_to_python_is_counted_with_why(server):
    _stays_kept(server, _READ)
    before = _state(server)
    asked = [_ask(server, _READ), *(_ask(server, _READ, body={"paged": True}) for _ in range(3))]
    assert [answer.status for answer in asked] == [200] * 4
    after = _state(server)
    passed = _passed(server, before["passed"])
    assert after["served"] - before["served"] + sum(passed.values()) == len(asked)
    assert set(passed) == {"no read of it is kept"}


def test_a_caller_whose_access_was_not_read_in_time_is_counted_so(postgres):  # noqa: F811
    env = {"PROVISA_CONFIG_RELOAD_INTERVAL": "600"}
    with _launched(
        postgres, "provisa_kept_busy_secured", setup=_SETUP, tables=_TABLES, auth=_AUTH, env=env
    ) as secured:
        who = _signed_in(secured, "stalled", "analyst")
        _stays_kept(secured, _READ, **who)
        _watcher(secured, reads=False)
        before = _state(secured)["passed"]
        time.sleep(5.5)
        assert _ask(secured, _READ, **who).status == 200
        assert _passed(secured, before) == {"its caller's access was not read in time": 1}


def test_a_source_that_goes_quiet_ends_its_own_kept_reads_and_no_others(postgres):  # noqa: F811
    """What is known of a source nobody queries is dropped on a schedule, and read again at its next
    query (``core.source_indexes``). Each decides that source's reads anew; one of another source,
    asked for all along, is the adapter's every time."""
    env = {"PROVISA_SOURCE_INDEXES_MINUTES": "0.1"}
    quiet = "SELECT id, zone FROM sales.trips ORDER BY id"  # of another source than _READ
    with _launched(postgres, "provisa_kept_quiet", setup=_SETUP, tables=_TABLES, env=env) as boot:
        rows = _kept(boot, quiet)
        _stays_kept(boot, _READ)
        # In use until now: it is read at the next look, and dropped at the one after.
        assert _kept(boot, quiet) == rows
        before = _state(boot)
        asked = 0

        def asked_until(done: Callable[[dict[str, Any]], bool]) -> None:
            nonlocal asked
            deadline = time.monotonic() + 60
            while not done(_state(boot)):
                assert time.monotonic() < deadline, _state(boot)
                assert _ask(boot, _READ).status == 200
                asked += 1

        asked_until(lambda now: now["kept"] < before["kept"])
        assert _passed(boot, before["passed"]) == {}
        assert _state(boot)["served"] == before["served"] + asked

        # Its next read is decided anew, and what is known of it is read again beside it.
        assert _ask(boot, quiet) == rows
        assert _passed(boot, before["passed"]) == {"no read of it is kept": 1}
        until = time.monotonic() + 15  # two looks more
        asked_until(lambda _now: time.monotonic() > until)
        assert _passed(boot, before["passed"]) == {"no read of it is kept": 1}
        assert _state(boot)["served"] == before["served"] + asked


def test_a_read_decided_as_what_is_known_of_a_source_changes_is_not_kept(monkeypatch):
    """It may be decided by what was known before, and its source's kept reads have ended by then."""
    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    monkeypatch.setattr(serving, "_open", True)
    monkeypatch.setattr(serving, "_answers_at", lambda _state, _path, _media=None: None)
    monkeypatch.setattr("provisa.auth.wiring.resolve_default_org_id", lambda _config: "acme")
    front: list[object] = []
    monkeypatch.setattr(serving, "_built", lambda *of: front.append(of))  # None: goes no further

    def keep(observed: http_graphql.Begun) -> int:
        """How far it got: 1 where a front was to be built for the read."""
        front.clear()
        assert not serving.keep(observed, SimpleNamespace(config=None), "acme", None, ())
        return len(front)

    def begun() -> http_graphql.Begun:
        asked = http_graphql._Asked("http", "/data/sql", [], b"{}")
        now = model_epochs.current(), model_epochs.sources_current(), model_epochs.tables_current()
        return http_graphql.Begun(*now, asked, secured=False, records=[])

    assert keep(begun()) == 1
    observed = begun()
    model_epochs.sources_moved("acme", {"sales-pg"})
    assert keep(observed) == 0
    assert keep(begun()) == 1


def test_a_glossary_changed_before_the_first_look_ends_the_reads_kept_under_the_old(monkeypatch):
    """A SPARQL read may be kept before the thread that tends the adapter first looks: a glossary
    that has moved by then ends it, as it would at any later look (REQ-2404)."""
    import asyncio
    import contextlib

    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    monkeypatch.setattr(serving, "_orgs", {"acme": [object()]})  # a read of acme is kept
    assert serving.glossary_holds("acme", "planned under")
    monkeypatch.setattr(
        "provisa.core.repositories.glossary_version.glossary_version",
        lambda _conn: asyncio.sleep(0, "moved since"),
    )
    monkeypatch.setattr(
        "provisa.api.middleware.response_headers.request_headers", lambda _state, _path: ()
    )

    @contextlib.asynccontextmanager
    async def acquire():
        yield None

    state = SimpleNamespace(admin_db=None, model_db=SimpleNamespace(acquire=acquire))
    assert serving._unannounced is None  # the first look
    before = model_epochs.current()
    asyncio.run(serving._look(state))
    assert serving._glossaries == {"acme": "moved since"}  # read, not "unread"
    assert model_epochs.current() != before


def test_a_glossary_read_that_does_not_answer_ends_the_reads_kept(monkeypatch):
    """Unknown is not unchanged: a look whose read of an org's glossary does not answer ends the
    reads kept there, as one that fails does, so none is served past the interval
    docs/arch/compiled-operations.md promises (REQ-2404)."""
    import asyncio
    import contextlib

    from provisa.api import kept_reads

    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    monkeypatch.setattr(serving, "_orgs", {"acme": [object()]})  # a read of acme is kept
    assert serving.glossary_holds("acme", "planned under")

    async def never(_conn: object) -> object:
        await asyncio.Event().wait()  # the control plane does not answer

    monkeypatch.setattr("provisa.core.repositories.glossary_version.glossary_version", never)
    monkeypatch.setattr(
        "provisa.api.middleware.response_headers.request_headers", lambda _state, _path: ()
    )

    @contextlib.asynccontextmanager
    async def acquire():
        yield None

    state = SimpleNamespace(admin_db=None, model_db=SimpleNamespace(acquire=acquire))
    before = model_epochs.current()

    async def looked() -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(serving._look(state), 10 * kept_reads.TEND_S)

    asyncio.run(looked())
    assert model_epochs.current() != before
