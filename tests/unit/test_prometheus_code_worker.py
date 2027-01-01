# Copyright (c) 2026 Kenneth Stott
# Canary: 8f2c61d4-0b7e-4a39-9d55-3e1a7b6c2f90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Prometheus source read by Provisa's Rust worker (REQ-2491) answers as the Python client does
(provisa/prometheus/fetch.py), value for value.

A real HTTP server on an ephemeral loopback port evaluates ``/api/v1/query_range`` as Prometheus
does: each series its query's metric and matchers select, sampled at ``start`` + k * ``step`` (the
start read to the millisecond) up to ``end``. Each case reads it through the worker and through
:func:`fetch.fetch_rows`, the clock fixed, and compares the rows: unfiltered they are the same
rows; with the read's label filters and timestamp bounds sent in the call (the PromQL's matchers,
the range narrowed on the same grid) they are the same rows once the statement's filter is
applied, as the engine applies it to what the worker answers."""

# Requirements: REQ-2491, REQ-2267, REQ-1689

from __future__ import annotations

import json
import math
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.prometheus import code_source as pc
from provisa.prometheus import fetch as pf

pytestmark = pytest.mark.unit

#: The fixed clock both reads end their range at.
NOW = datetime(2026, 12, 27, 12, 0, 0, 123456, tzinfo=UTC)

SERIES = [
    {"__name__": "up", "job": "api", "instance": "a:1"},
    {"__name__": "up", "job": "api", "instance": "b:2"},
    {"__name__": "up", "job": "db", "instance": "c.3"},
    {"__name__": "up", "job": 'web"x', "instance": "d|4"},
    {"__name__": "up", "instance": "e:5"},  # no job label
    {"__name__": "other", "job": "api", "instance": "a:1"},
]


def _value(series: int, at_ms: int) -> str:
    """Each series' sample at ``at_ms``: a number, NaN and the infinities among them."""
    k = (at_ms // 1000) % 7
    if series == 1 and k == 3:
        return "NaN"
    if series == 2 and k == 4:
        return "+Inf"
    if series == 3 and k == 5:
        return "-Inf"
    return str(series * 10 + k + 0.25)


def _unquoted(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m.group(1), m.group(1)), text)


_MATCHER = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)(=~|!~|!=|=)"((?:[^"\\]|\\.)*)"')


def _selects(query: str) -> Callable[[dict], bool]:
    """Which series ``query`` (``metric`` or ``metric{matchers}``) selects, as Prometheus reads
    it: an absent label is the empty string, a regular expression is anchored."""
    found = re.fullmatch(r"([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?", query)
    assert found is not None, f"the scripted server reads no query {query!r}"
    metric, body = found.group(1), found.group(2)
    matchers = (
        [(m.group(1), m.group(2), _unquoted(m.group(3))) for m in _MATCHER.finditer(body)]
        if body
        else []
    )

    def selected(series: dict) -> bool:
        if series["__name__"] != metric:
            return False
        for label, op, value in matchers:
            held = series.get(label, "")
            if op == "=" and held != value:
                return False
            if op == "!=" and held == value:
                return False
            if op == "=~" and re.fullmatch(value, held) is None:
                return False
        return True

    return selected


def _instant(text: str) -> int:
    """A time parameter as Prometheus reads it: float seconds, to the millisecond."""
    seconds = float(text)
    whole = math.floor(seconds)
    return whole * 1000 + round((seconds - whole) * 1000)


@dataclass
class Prometheus:
    url: str = ""
    requests: list[tuple[str, dict[str, list[str]], dict[str, str]]] = field(default_factory=list)
    status: int = 200
    refusal: dict | None = None


@contextmanager
def prometheus() -> Iterator[Prometheus]:
    served = Prometheus()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- http.server's name
            parts = urlsplit(self.path)
            params = parse_qs(parts.query, keep_blank_values=True)
            served.requests.append(
                (parts.path, params, {k.lower(): v for k, v in self.headers.items()})
            )
            if served.refusal is not None:
                body = served.refusal
            else:
                assert parts.path.endswith("/api/v1/query_range")
                selected = _selects(params["query"][0])
                start, end = _instant(params["start"][0]), _instant(params["end"][0])
                step = int(params["step"][0]) * 1000
                result = []
                for n, series in enumerate(SERIES):
                    if not selected(series):
                        continue
                    values = [[at / 1000, _value(n, at)] for at in range(start, end + 1, step)]
                    result.append({"metric": series, "values": values})
                body = {"status": "success", "data": {"resultType": "matrix", "result": result}}
            data = json.dumps(body).encode()
            self.send_response(served.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}/prom"
    try:
        yield served
    finally:
        server.shutdown()
        server.server_close()


class _Fixed(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ANN001, ANN206 -- datetime's own signature
        return NOW


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(pf, "datetime", _Fixed)
    monkeypatch.setattr(pc, "clock", NOW.timestamp)


TABLES = {
    "up": {"metric": "up", "value_column": "value", "range": "10m", "labels": ["instance", "job"]},
}
COLUMNS = ["timestamp", "value", "instance", "job"]
MAPPING = {"tables": [{"name": "up", "metric": "up", "default_range": "10m"}]}


class Read:
    """A Prometheus source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Prometheus, token: str | None) -> None:
        pc.write_code(tmp_path, {"server": served.url, "token": token, "tables": TABLES})
        self.code = pc.PrometheusCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        grant = services.ServiceGrant(
            org_id="acme",
            source_id="prom-src",
            secrets={"credential": token} if token else {},
            admin_db=None,
        )
        self.worker = w.Worker("prom-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, filters: list[dict] | None = None) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("up")
        given = {"filters": filters or [], "order_by": [], "limit": None, "columns": COLUMNS}
        batches = self.worker.rows(
            "up",
            "table",
            [],
            [],
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=given,
        )
        return [row for batch in batches for row in batch]

    def stop(self) -> None:
        self.worker.stop()


@pytest.fixture
def read(tmp_path, monkeypatch):
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"prom": "t0ken"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[Read] = []

    def start(served: Prometheus, token: str | None = None) -> Read:
        started.append(Read(tmp_path, served, token))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def _python(served: Prometheus, token: str | None = None) -> list[dict]:
    conn = pf.PrometheusConnection.build(served.url, token=token)
    return pf.fetch_rows(conn, MAPPING, "up", COLUMNS)


def _same(rows: list[dict]) -> list[tuple]:
    """Rows as comparable values: a NaN is equal to a NaN."""
    return [
        tuple("nan" if isinstance(v, float) and math.isnan(v) else v for v in row.values())
        for row in rows
    ]


def test_an_unfiltered_read_answers_the_python_clients_rows_from_its_request(read):
    with prometheus() as served:
        worker_rows = read(served).rows()
        python_rows = _python(served)
    assert worker_rows and _same(worker_rows) == _same(python_rows)
    assert [list(r) for r in worker_rows] == [COLUMNS] * len(worker_rows)
    # The same call: its path under the server's own, the query, and the range as Python sends it.
    (worker_path, worker_params, _), (python_path, python_params, _) = served.requests
    assert worker_path == python_path == "/prom/api/v1/query_range"
    assert worker_params == python_params
    assert any(isinstance(r["value"], float) and math.isinf(r["value"]) for r in worker_rows)
    assert all(r["timestamp"].tzinfo is not None for r in worker_rows)


_FILTERS = [
    ([{"column": "job", "op": "eq", "value": "api"}], 'up{job="api"}'),
    ([{"column": "job", "op": "ne", "value": "api"}], 'up{job!="api"}'),
    ([{"column": "job", "op": "in", "value": ["db", 'web"x']}], 'up{job=~"db|web\\"x"}'),
    ([{"column": "instance", "op": "like", "value": "%.3"}], 'up{instance=~"(?s:.)*\\\\.3"}'),
    ([{"column": "instance", "op": "like", "value": "d|_"}], 'up{instance=~"d\\\\|(?s:.)"}'),
    (
        [
            {"column": "job", "op": "eq", "value": "api"},
            {"column": "instance", "op": "eq", "value": "b:2"},
        ],
        'up{job="api",instance="b:2"}',
    ),
]


def _kept(row: dict, filters: list[dict]) -> bool:
    """The statement's filter, as the engine applies it to the rows."""
    for f in filters:
        held, value = row[f["column"]], f["value"]
        if f["op"] == "eq" and held != value:
            return False
        if f["op"] == "ne" and (held is None or held == value):
            return False
        if f["op"] == "in" and held not in value:
            return False
        if f["op"] == "like":
            pattern = "".join(
                ".*" if c == "%" else "." if c == "_" else re.escape(c) for c in value
            )
            if held is None or re.fullmatch(pattern, held, re.S) is None:
                return False
        if f["op"] in ("gt", "gte", "lt", "lte"):
            bound = datetime.fromisoformat(value["$date"])
            ok = {
                "gt": held > bound,
                "gte": held >= bound,
                "lt": held < bound,
                "lte": held <= bound,
            }[f["op"]]
            if not ok:
                return False
    return True


@pytest.mark.parametrize(("filters", "query"), _FILTERS)
def test_a_label_filter_is_sent_as_a_matcher_and_keeps_the_python_clients_rows(
    read, filters, query
):
    with prometheus() as served:
        worker_rows = read(served).rows(filters)
        python_rows = _python(served)
    assert served.requests[0][1]["query"] == [query]
    kept = [r for r in python_rows if _kept(r, filters)]
    assert kept and _same([r for r in worker_rows if _kept(r, filters)]) == _same(kept)
    # Only what the matchers select is read: nothing the filter drops is sent but the
    # superset PromQL's absent label allows.
    assert len(worker_rows) < len(python_rows)


def _at(offset: timedelta) -> dict:
    return {"$date": (NOW + offset).isoformat()}


@pytest.mark.parametrize(
    "bounds",
    [
        [("gte", timedelta(minutes=-3, seconds=-7))],
        [("gt", timedelta(minutes=-3)), ("lt", timedelta(minutes=-1, seconds=-1))],
        [("lte", timedelta(minutes=-9, seconds=-30))],
    ],
)
def test_a_timestamp_bound_narrows_the_range_on_the_python_clients_grid(read, bounds):
    filters = [{"column": "timestamp", "op": op, "value": _at(off)} for op, off in bounds]
    with prometheus() as served:
        worker_rows = read(served).rows(filters)
        python_rows = _python(served)
    kept = [r for r in python_rows if _kept(r, filters)]
    assert kept and _same([r for r in worker_rows if _kept(r, filters)]) == _same(kept)
    assert len(worker_rows) < len(python_rows)
    worker_params = served.requests[0][1]
    python_params = served.requests[1][1]
    assert worker_params["step"] == python_params["step"]
    # Within the Python client's range, as Prometheus reads both (to the millisecond).
    assert _instant(worker_params["start"][0]) >= _instant(python_params["start"][0])
    assert _instant(worker_params["end"][0]) <= _instant(python_params["end"][0])


def test_bounds_no_point_of_the_range_is_within_make_no_call(read):
    filters = [{"column": "timestamp", "op": "gt", "value": _at(timedelta(hours=1))}]
    with prometheus() as served:
        assert read(served).rows(filters) == []
        assert served.requests == []


def test_the_token_is_read_from_its_declared_secret(read):
    with prometheus() as served:
        read(served, "${secret:prom}").rows()
        _python(served, "t0ken")
    worker_headers, python_headers = served.requests[0][2], served.requests[1][2]
    assert worker_headers["authorization"] == python_headers["authorization"] == "Bearer t0ken"


def test_a_refused_query_is_raised_with_the_python_clients_words(read):
    with prometheus() as served:
        served.refusal = {"status": "error", "errorType": "bad_data", "error": "parse error"}
        with pytest.raises(w.CodeFailed) as failed:
            read(served).rows()
        with pytest.raises(ValueError) as python_failed:
            _python(served)
    assert str(python_failed.value) == "Prometheus API error: bad_data: parse error"
    assert f"ValueError: {python_failed.value}" in str(failed.value)


def test_a_failed_status_is_raised_as_the_python_client_raises_it(read):
    with prometheus() as served:
        served.status = 503
        served.refusal = {"status": "error"}
        with pytest.raises(w.CodeFailed) as failed:
            read(served).rows()
        import httpx

        with pytest.raises(httpx.HTTPStatusError) as python_failed:
            _python(served)
    said = str(python_failed.value).split("\n")[0]
    assert said.startswith("Server error '503 Service Unavailable'")
    assert said in str(failed.value)
