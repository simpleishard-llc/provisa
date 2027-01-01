# Copyright (c) 2026 Kenneth Stott
# Canary: 3fa95d72-e8c0-4b16-9d4f-62b7a1c5e08d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a JSON:API (``GET /data/jsonapi/...``) or OData (``GET /data/odata/...``) read kept for
the compiled HTTP adapter is answered as Python answers it.

Each answer is compared with that of a pipeline that keeps nothing (tests/kept_reads_main.py): a
server of its own (``plain``), or, where the test changes the server or its data, a request to the
same one that carries a ``baggage`` header."""

# Requirements: REQ-2404, REQ-256, REQ-257, REQ-2193

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import quote, urlencode

import psutil
import pytest

from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    Answer,
    Records,
    _connect,
    _launched,
    _locked,
    _query_log,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    postgres,  # noqa: F401 -- the fixture the servers stand on
)
from tests.unit.test_http_rest_adapter import (
    _MODEL,
    _any_order,
    _ask,
    _kept,
    _never_kept,
    _stays_kept,
    _write_source,
)
from tests.unit.test_http_sql_adapter import _role, _rule


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_documents", **_MODEL) as boot:
        yield boot


@pytest.fixture(scope="module")
def plain(postgres):  # noqa: F811
    """The same model and rows, where no read of a table by GET is kept."""
    with _launched(
        postgres, "provisa_kept_documents_plain", **_MODEL, env={"KEPT_READS_NO_REST": "1"}
    ) as boot:
        yield boot
        assert _state(boot)["served"] == 0


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _jsonapi(resource: str, **params: Any) -> str:
    named = {k.replace("__", "[") + "]" if "__" in k else k: v for k, v in params.items()}
    return f"/data/jsonapi/sales/{resource}{'?' + urlencode(named) if named else ''}"


def _odata(path: str, **options: Any) -> str:
    string = "&".join(f"${name}={quote(str(value))}" for name, value in options.items())
    return f"/data/odata/{path}{'?' + string if string else ''}"


READS: dict[str, str] = {
    "jsonapi: nothing asked": _jsonapi("orders"),
    "jsonapi: every kind of value": _jsonapi("trips", sort="id"),
    "jsonapi: other kinds of value": _jsonapi("parcels", sort="id"),
    "jsonapi: arrays, floats and moments": _jsonapi("kinds", sort="-id"),
    "jsonapi: a page with one after it": _jsonapi("stops", sort="id", page__size=2),
    "jsonapi: the last page": _jsonapi("stops", sort="id", page__size=2, page__number=2),
    "jsonapi: some fields": _jsonapi("orders", sort="id", fields__orders="region"),
    "jsonapi: a filter": _jsonapi("stops", filter__id=1),
    "jsonapi: no row": _jsonapi("orders", filter__id=99),
    "jsonapi: a related resource": _jsonapi("stops", sort="id", include="order"),
    "jsonapi: related resources": _jsonapi("stops", sort="id", include="links"),
    "jsonapi: one resource": "/data/jsonapi/sales/orders/1",
    "jsonapi: an aggregate": _jsonapi("stops", aggregate="count,max"),
    "jsonapi: groups": _jsonapi("kinds", groupBy="owner", aggregate="count"),
    "odata: nothing asked": _odata("s__orders"),
    "odata: every kind of value": _odata("trips", orderby="id"),
    "odata: a page of some": _odata("s__stops", select="id,zone", orderby="id desc", top=2, skip=1),
    "odata: a filter": _odata("s__stops", filter="id gt 1", orderby="id"),
    "odata: no row": _odata("s__orders", filter="id eq 99"),
    "odata: a related row": _odata("s__stops", expand="order", orderby="id"),
    "odata: related rows": _odata("s__stops", expand="links($top=1)", orderby="id"),
    "odata: a navigation": "/data/odata/s__stops(1)/links",
}


@pytest.mark.parametrize("logged", [True, False], ids=["audited", "not audited"])
@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_kept_read_is_answered_and_recorded_as_python_does(
    server, plain, records, name, logged, role
):
    target = READS[name]
    # OData's document names the service by the host it was reached at.
    how = {"role": role, "Host": "data.example"}
    _query_log(server, logged)
    pythons = _ask(plain, target, **how)
    if pythons.status != 200:
        # A role is refused what it may not read alike.
        assert role == "masked" and pythons.status in (400, 403, 404, 500), pythons
        assert _never_kept(server, target, **how) == pythons
        return
    _kept(server, target, **how)
    records.settled()

    served = _state(server)["served"]
    assert _ask(server, target, **how) == pythons
    assert _state(server)["served"] == served + 1
    if logged:
        kept = records.take(1)
        _ask(server, target, **how, **_PYTHONS)  # a record names this server's tables
        assert kept == records.take(1)
    else:
        assert records.rest() == []


def _document(answer: Answer) -> dict[str, Any]:
    assert answer.status == 200, answer
    return json.loads(answer.body)


def test_the_reads_compared_hold_what_they_are_named_for(server):
    """So that no comparison above is of two empty answers."""
    page = _document(_kept(server, READS["jsonapi: a page with one after it"]))
    assert len(page["data"]) == 2 and page["links"]["next"]
    last = _document(_kept(server, READS["jsonapi: the last page"]))
    assert len(last["data"]) == 1 and not last["links"].get("next")
    for name in ("a related resource", "related resources"):
        assert _document(_kept(server, READS[f"jsonapi: {name}"]))["included"]
    assert _document(_kept(server, READS["jsonapi: one resource"]))["data"]["id"] == "1"
    assert _document(_kept(server, READS["jsonapi: an aggregate"]))["meta"]["aggregate"]
    assert len(_document(_kept(server, READS["jsonapi: groups"]))["data"]) == 2
    rows = _document(_kept(server, READS["odata: related rows"]))["value"]
    assert len(rows[0]["links"]) == 1  # of two
    assert _document(_kept(server, READS["odata: a navigation"]))["value"]


def test_odata_names_the_service_by_each_requests_own_host(server, plain):
    target = READS["odata: a related row"]
    for host in ("a.example", "b.example:8443", "a.example"):
        _stays_kept(server, target, Host=host)
        answer = _ask(server, target, Host=host)
        assert _document(answer)["@odata.context"].startswith(f"http://{host}/data/odata/")
        assert answer == _ask(plain, target, Host=host)
    assert ("odata-version", "4.0") in answer.headers


def test_reads_that_differ_in_a_value_are_each_named_by_their_own(server, plain):
    """The links of each document repeat its own request's filter."""
    for of in (
        lambda value: _jsonapi("stops", filter__id=value, sort="id"),
        lambda value: _odata("s__stops", filter=f"id ge {value}", orderby="id", top=1),
    ):
        for value in (1, 2, 3, 99):
            _stays_kept(server, of(value))
        for value in (3, 1, 99, 2):
            assert _ask(server, of(value)) == _ask(plain, of(value)), value


# -- what stays Python's --------------------------------------------------------------------------

_PAGE = READS["jsonapi: a page with one after it"]
_SET = READS["odata: a filter"]


@pytest.mark.parametrize(
    ("target", "how"),
    [
        (_PAGE, {"accept": "application/json"}),
        (_PAGE, {"accept": "application/vnd.api+json;ext=x"}),
        (_PAGE, {"Content-Type": "application/vnd.api+json;ext=x"}),
        (_PAGE, {"X-Provisa-Stats": "true"}),
        (_PAGE, {"method": "POST"}),
        (_PAGE + "&page%5Btotal%5D=true", {}),
        (_PAGE + "&nothing=1", {}),
        (_jsonapi("stops", filter__nothing=1), {}),
        (_jsonapi("nowhere"), {}),
        ("/data/jsonapi/sales/orders/99", {}),
        ("/data/jsonapi/sales/orders/x", {}),
        (_SET, {"X-Provisa-Stats": "true"}),
        (_SET, {"method": "POST"}),
        (_SET + "&$count=true", {}),
        (_SET + "&nothing=1", {}),
        (_odata("s__stops", filter="nothing eq 1"), {}),
        (_odata("s__stops", top=0), {}),
        (_odata("s__stops/$count"), {}),
        (_odata("$metadata"), {}),
        (_odata("nowhere"), {}),
        ("/data/odata/s__stops(99)/links", {}),
    ],
)
def test_what_only_python_answers_is_never_kept(server, plain, target, how):
    pythons = _ask(plain, target, **how)
    answer = _never_kept(server, target, **how)
    if "X-Provisa-Stats" not in how:  # a time split is each answer's own
        assert _any_order(answer) == _any_order(pythons)


def test_a_kept_resource_that_is_gone_is_answered_as_python_answers_it(server):
    """One resource's document, and one row's navigation, are Python's to refuse when no row is
    there any more."""
    _write_source(server, "INSERT INTO public.stops (id) VALUES (50)")
    try:
        targets = ("/data/jsonapi/sales/stops/50", "/data/odata/s__stops(50)/links")
        for target in targets:
            _stays_kept(server, target)
    finally:
        _write_source(server, "DELETE FROM public.stops WHERE id = 50")
    for target in targets:
        gone = _ask(server, target)
        assert gone.status == 404
        assert gone == _ask(server, target, **_PYTHONS)


@pytest.mark.parametrize("target", [_PAGE, _SET])
def test_a_write_is_read_by_the_next_request(server, target):
    before = _kept(server, target)
    _write_source(server, "UPDATE public.stops SET zone = 'moved' WHERE id = 2")
    try:
        after = _ask(server, target)
        assert after != before
        assert after == _ask(server, target, **_PYTHONS)
    finally:
        _write_source(server, "UPDATE public.stops SET zone = NULL WHERE id = 2")


@pytest.mark.parametrize(
    "target",
    [
        _jsonapi("stops", filter__id=3, include="links"),
        _odata("s__stops", filter="id eq 3", expand="links"),
    ],
)
def test_a_list_of_the_role_s_limit_is_pythons(server, target):
    """A list of exactly as many entries may have been cut, which the answer says (REQ-005)."""
    _set(server, limits__default_row_limit=2)
    try:
        _stays_kept(server, target)  # of one link
        _write_source(server, "INSERT INTO public.links (id, trip_id, order_id) VALUES (9, 3, 1)")
        try:
            served = _state(server)["served"]
            full = _ask(server, target)
            assert _state(server)["served"] == served
            assert full == _ask(server, target, **_PYTHONS)
            assert "x-provisa-warnings" in dict(full.headers)
        finally:
            _write_source(server, "DELETE FROM public.links WHERE id = 9")
    finally:
        _set(server, limits__default_row_limit=None)


@pytest.mark.parametrize("target", [_PAGE, _SET])
def test_a_role_s_row_limit_is_said_as_python_says_it(server, target):
    _set(server, limits__default_row_limit=2)
    try:
        for _ in range(4):
            assert _ask(server, target) == _ask(server, target, **_PYTHONS)
    finally:
        _set(server, limits__default_row_limit=None)


@pytest.mark.parametrize("target", [_PAGE, _SET])
def test_the_sources_failure_is_answered_as_python_answers_it(server, target):
    _kept(server, target)
    _write_source(server, "ALTER TABLE public.stops RENAME TO stops_away")
    try:
        failed = _ask(server, target)
        pythons = _ask(server, target, **_PYTHONS)
    finally:
        _write_source(server, "ALTER TABLE public.stops_away RENAME TO stops")
    assert failed.status >= 500
    assert failed == pythons
    assert _ask(server, target).status == 200


@pytest.mark.parametrize("target", [_PAGE, _SET])
def test_a_kept_read_ends_at_the_requests_deadline_as_python_ends_it(server, target):
    _set(server, limits__request_timeout=2)
    try:
        _kept(server, target)
        with _locked(server, "stops") as waiting:
            start = time.monotonic()
            late = _ask(server, target)
            assert 1.5 < time.monotonic() - start < 10
            pythons = _ask(server, target, **_PYTHONS)
            _until(lambda: waiting() == 0)
        assert late.status == 504
        assert late == pythons
    finally:
        _set(server, limits__request_timeout=None)


def test_one_callers_rows_are_never_anothers(postgres):  # noqa: F811
    """Two callers of one role, whose rule reads who they are: each reads their own rows."""
    with _launched(
        postgres,
        "provisa_kept_documents_secured",
        **_MODEL,
        auth=_AUTH,
        env={"PROVISA_CONFIG_RELOAD_INTERVAL": "600"},
        roles=[_role("masked"), _role("owner")],
        rls_rules=[_rule("owner", "owner = current_setting('provisa.user_id')")],
    ) as boot:
        callers = {name: _signed_in(boot, name, "owner") for name in ("alice", "bob")}
        for target in (
            _jsonapi("kinds", sort="id"),
            _odata("s__kinds", select="id,owner", orderby="id"),
        ):
            seen = {}
            for name in ("alice", "bob", "alice"):
                who = callers[name]
                pythons = _ask(boot, target, role="owner", **who, **_PYTHONS)
                assert pythons.status == 200, pythons
                seen[name] = pythons
                _stays_kept(boot, target, role="owner", **who)
                assert _ask(boot, target, role="owner", **who) == pythons
            assert seen["alice"].body != seen["bob"].body
            nobody = _ask(boot, target, role="owner")
            assert nobody.status == 401
            assert nobody == _ask(boot, target, role="owner", **_PYTHONS)


def test_a_kept_reads_span_and_metrics_are_pythons(postgres):  # noqa: F811
    env = {"OTEL_SDK_DISABLED": "false"}
    with _launched(postgres, "provisa_kept_documents_traced", **_MODEL, env=env) as boot:

        def signals(path: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            time.sleep(1.5)  # the adapter's are written by the thread that tends it
            with _connect(boot) as sock:
                asked = f"/test/signals?path={path}&method=GET"
                seen = json.loads(_send(sock, "GET", asked, b"", {}).body)
            span = seen["spans"][0]
            assert span.pop("duration_ms") > 0
            for own in ("ts", "trace_id", "span_id"):
                del span[own]
            assert span["attrs"].pop("net.peer.port") > 0
            # A kept read runs none of the pipeline's stages, nor the one that names the field.
            for stage in [k for k in span["attrs"] if k.startswith("stage.")]:
                del span["attrs"][stage]
            span["attrs"].pop("graphql.field", None)
            return span, seen["counted"][-1:]

        for target in (_PAGE, _SET, READS["jsonapi: an aggregate"], READS["odata: a navigation"]):
            path = target.partition("?")[0]
            _ask(boot, target, **_PYTHONS)
            pythons = signals(path)
            _kept(boot, target)
            assert signals(path) == pythons


@pytest.mark.parametrize("name", ["jsonapi: a related resource", "odata: a related row"])
def test_the_processors_time_a_kept_read_takes(server, name, capsys):
    """Requests a second and CPU a request, on one connection, by each path."""
    target = READS[name]
    _query_log(server, False)
    _stays_kept(server, target)
    worker = psutil.Process(server.worker_pids()[0])

    def spent() -> float:
        times = worker.cpu_times()
        return times.user + times.system

    def measured(sock: Any, count: int, headers: dict[str, str]) -> tuple[float, float]:
        asked = {"X-Provisa-Role": "analyst", **headers}
        _send(sock, "GET", target, b"", asked)
        before, start = spent(), time.monotonic()
        for _ in range(count):
            _send(sock, "GET", target, b"", asked)
        took = time.monotonic() - start
        time.sleep(1.0)  # what is left to settle is the requests' too
        return (spent() - before) / count * 1000, count / took

    with _connect(server) as sock:
        before = measured(sock, 500, _PYTHONS)
        served = _state(server)["served"]
        after = measured(sock, 4000, {})
    assert _state(server)["served"] == served + 4001
    with capsys.disabled():
        for path, (cpu, rate) in (("Python", before), ("kept", after)):
            print(f"\n{name}, {path}: {cpu:.3f} ms of CPU a request, {rate:.0f} requests a second")
    assert after[0] < before[0] / 5
