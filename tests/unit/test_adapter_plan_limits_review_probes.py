# Copyright (c) 2026 Kenneth Stott
# Canary: 06b1b6ad-e7c4-4e1a-a15b-2b8de3fec1ed
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probes of perf/adapter-plan-limits: on a hosted deployment (the commercial plugin
loaded), a read under an org's plan stays Python's, as pgwire's kept plans do
(pgwire/served_plan.py): Python asks the org's plan on every request, so a change of plan applies
on the next read, in every worker, with no signal of the change (REQ-2404, REQ-1044). Each probe
states what must hold for the adapter to answer no read Python's plan limits refuse."""

# Requirements: REQ-2404, REQ-1044

from __future__ import annotations

import json
from typing import Any

import pytest
import redis

from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _ask,
    _connect,
    _launched,
    _send,
    _state,
    postgres,  # noqa: F401 -- a fixture
)

# -- a row by a declared key the source does not hold unique ----------------------------------------

#: ``id`` is declared the key (``is_primary_key``) and the source holds no such constraint: id 1
#: has three rows, id 2 one.
_DUPES_TABLE = """
CREATE TABLE public.dupes (id integer, label text);
INSERT INTO public.dupes VALUES (1, 'a'), (1, 'b'), (1, 'c'), (2, 'd')
"""
_SEEN = ["org_admin", "analyst", "masked"]
_DUPE_BY_KEY = "query($id: Int!) { dupes_by_pk(id: $id) { id label } }"


@pytest.fixture(scope="module")
def store():
    held = ServedRedis()
    yield held
    held.stop()


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    env = {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": store.url()}
    dupes = {
        "source_id": "fares-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "dupes",
        "columns": [
            {"name": "id", "data_type": "integer", "visible_to": _SEEN, "is_primary_key": True},
            {"name": "label", "data_type": "varchar", "visible_to": _SEEN},
        ],
    }
    with _launched(
        postgres,
        "provisa_plan_limits_probes",
        env=env,
        setup=_DUPES_TABLE,
        tables=(dupes,),
    ) as boot:
        yield boot


def _put_plan(boot: Any, plan: str | None) -> None:
    with _connect(boot) as sock:
        sent = json.dumps({"plan": plan}).encode()
        assert _send(sock, "PUT", "/test/plan", sent, {}).status == 200


@pytest.fixture
def on_plan(server, store):
    """Puts the server's orgs on a plan for the test; none after it."""
    redis.Redis.from_url(store.url()).flushall()
    yield lambda plan: _put_plan(server, plan)
    _put_plan(server, None)


@pytest.fixture
def trial(server, on_plan):
    on_plan("trial")
    return server


@pytest.mark.parametrize("plan", ["trial", "pro"])
def test_probe_a_read_under_a_hosted_plan_is_not_kept(server, on_plan, plan):
    """Python asks ``caps_for_org`` on every request; a kept read would never ask again, and nothing
    in Provisa says a plan changed (finding A). So no read under a plan is kept, one the plan never
    refuses (``trial``: a row by its key; ``pro``: no limit) included: each is Python's answer."""
    on_plan(plan)
    pythons = _ask(server, _DUPE_BY_KEY, {"id": 2}, **_PYTHONS)
    assert pythons.status == 200, pythons
    served = _state(server)["served"]
    for _ in range(6):
        answer = _ask(server, _DUPE_BY_KEY, {"id": 2})
        assert (answer.status, json.loads(answer.body)) == (200, json.loads(pythons.body))
    assert _state(server)["served"] == served, "the adapter answered a read under a plan"


def test_probe_a_row_by_a_key_the_source_repeats_is_answered_as_python_answers_it(trial):
    """The trial answers at most two rows of a statement. A read by its declared key is asked for
    one key, then for a key the source holds three rows of: the answer must be what Python
    answers."""
    for _ in range(3):
        assert _ask(trial, _DUPE_BY_KEY, {"id": 2}).status == 200
    pythons = _ask(trial, _DUPE_BY_KEY, {"id": 1}, **_PYTHONS)
    served = _state(trial)["served"]
    answer = _ask(trial, _DUPE_BY_KEY, {"id": 1})
    by_adapter = _state(trial)["served"] > served
    assert (answer.status, json.loads(answer.body)) == (pythons.status, json.loads(pythons.body)), (
        f"adapter answered: {by_adapter}; Python {pythons.status} {pythons.body!r}; "
        f"this request {answer.status} {answer.body!r}"
    )
