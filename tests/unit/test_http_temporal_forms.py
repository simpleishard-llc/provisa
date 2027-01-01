# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c1f7e-6a92-4b3d-9e48-c17f2ab86035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL over HTTP and Cypher over HTTP write a date, time or timestamp in its one JSON form, read
from the source and served from the response cache alike (REQ-1908, amended 2026-12-12, PG JSON
FORM): PostgreSQL's own JSON of it in a UTC session, so a BC date or a year past 9999 is
``0044-03-15T01:02:03 BC`` and ``10000-01-01``, an infinite one its name, a timestamptz in UTC.
Cypher keeps openCypher's form of a value openCypher writes (REQ-2173): a date time at its own
offset, a clock without zero seconds."""

# Requirements: REQ-1908, REQ-2171, REQ-2173

from __future__ import annotations

import json
from datetime import timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import psycopg
import pytest
from psycopg.adapt import AdaptersMap, Transformer
from psycopg.pq import Format

from provisa.executor.drivers.postgresql import _configure
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_cache_before_route import pipe  # noqa: F401  (the shared pipeline fixture)

pytestmark = pytest.mark.asyncio

_OIDS = {"date": 1082, "timestamp": 1114, "timestamptz": 1184, "timetz": 1266}
_COLUMNS = {"d": "date", "ts": "timestamp", "tz": "timestamptz", "clock": "timetz"}

# PostgreSQL's text of each row's values, as its session at -05:00 sends them; then what its JSON
# writes of them in UTC.
_ROWS = [
    (
        ("0044-03-15 BC", "0044-03-15 01:02:03.5 BC", "0044-03-15 07:00:00-05 BC", "01:02:03.5+02"),
        ("0044-03-15 BC", "0044-03-15T01:02:03.5 BC", "0044-03-15T12:00:00+00:00 BC"),
        "01:02:03.5+02:00",
    ),
    (
        ("10000-01-01", "10000-01-01 00:00:00", "9999-12-31 23:00:00-05", "00:00:00-05:30"),
        ("10000-01-01", "10000-01-01T00:00:00", "10000-01-01T04:00:00+00:00"),
        "00:00:00-05:30",
    ),
    (
        ("infinity", "-infinity", "infinity", "23:59:59+00"),
        ("infinity", "-infinity", "infinity"),
        "23:59:59+00:00",
    ),
    (
        ("2026-01-01", "2026-01-01 12:00:00.25", "2026-01-01 12:00:00.5-05", "12:00:00+00"),
        ("2026-01-01", "2026-01-01T12:00:00.25", "2026-01-01T17:00:00.5+00:00"),
        "12:00:00+00:00",
    ),
]
_WRITTEN = [dict(zip(_COLUMNS, (*dated, clock))) for _, dated, clock in _ROWS]


class _Conn:
    """What ``_configure`` sets up on a connection: its adapters."""

    def __init__(self) -> None:
        self.adapters = AdaptersMap(psycopg.adapters)
        self.connection = None


def _read(kind: str, text: str) -> Any:  # noqa: ANN401 — whatever the driver's loader answers
    """``text`` as the product's PostgreSQL driver reads it."""
    conn = _Conn()
    _configure(conn)  # type: ignore[arg-type]
    loader = Transformer(conn).get_loader(_OIDS[kind], Format.TEXT)  # type: ignore[arg-type]
    value = loader.load(text.encode())
    if kind == "timestamptz" and text.startswith("2026"):
        # A connection's loader reads an instant in its session's zone; one of no connection, UTC.
        return value.astimezone(timezone(timedelta(hours=-5)))
    return value


class _Postgres(_Source):
    """The source's direct read: each row of ``_ROWS`` as the driver reads it, with its types."""

    async def execute_native(self, pools, source_id, statement, span_attrs=None):
        from provisa.executor.result import QueryResult

        self.statements.append((source_id, statement.text, list(statement.values)))
        kinds = list(_COLUMNS.values())
        rows = [tuple(_read(k, t) for k, t in zip(kinds, texts)) for texts, _, _ in _ROWS]
        return QueryResult(rows=rows, column_names=list(_COLUMNS), column_types=kinds)


@pytest.fixture
def served(pipe):  # noqa: F811
    """The one pipeline over a direct source whose table holds a column of each temporal type."""
    state = pipe.state
    state.federation_engine = _Postgres(lambda sql, params: [])
    state.tables[0]["columns"] = [
        {"column_name": c, "data_type": k, "visible_to": ["analyst"]} for c, k in _COLUMNS.items()
    ]
    state.cypher_label_maps = {}
    state.schemas = {"analyst": MagicMock()}
    state.schema_build_cache = {
        "tables": None,
        "relationships": None,
        "column_types": {
            1: [
                SimpleNamespace(column_name=c, data_type=k, subtype=None, native_type=None)
                for c, k in _COLUMNS.items()
            ]
        },
    }
    state.contexts["analyst"].aggregate_columns[1] = list(_COLUMNS.items())
    return pipe


def _request() -> MagicMock:
    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    return request


async def _sql(*, cached: bool, results: str | None = None) -> Any:  # noqa: ANN401 — a Response
    from provisa.api.data.endpoint_dev import SQLRequest, sql_endpoint

    lead = "-- @provisa cache=true\n" if cached else ""
    asked = {"sql": f"{lead}SELECT o.d, o.ts, o.tz, o.clock FROM sales.orders o"}
    if results is not None:
        asked["results"] = results
    return await sql_endpoint(
        _request(), SQLRequest(**asked), x_provisa_role=None, accept=None, x_provisa_stats=None
    )


async def _cypher(*, cached: bool) -> Any:  # noqa: ANN401 — a Response
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    lead = "// @provisa cache=true\n" if cached else ""
    query = f"{lead}MATCH (o:Orders) RETURN o.d AS d, o.ts AS ts, o.tz AS tz, o.clock AS clock"
    return await cypher_query(
        CypherRequest(query=query, variables={}), _request(), query_id=None, x_provisa_stats=None
    )


async def test_sql_over_http_writes_each_temporal_as_postgresqls_json(served):
    answer = await _sql(cached=False)
    assert json.loads(answer.body)["data"]["sql"] == _WRITTEN


async def test_sql_over_http_answered_per_statement_writes_the_same(served):
    answer = await _sql(cached=False, results="each")
    (entry,) = json.loads(answer.body)["results"]
    assert entry["data"] == [list(row.values()) for row in _WRITTEN]


async def test_a_cached_sql_answer_writes_what_its_miss_wrote(served):
    miss = await _sql(cached=True)
    assert miss.headers["X-Provisa-Cache"] == "MISS"
    assert json.loads(miss.body)["data"]["sql"] == _WRITTEN
    # The first hit is encoded from the entry's rows, the second is the bytes kept beside it.
    for _ in range(2):
        hit = await _sql(cached=True)
        assert hit.headers["X-Provisa-Cache"] == "HIT"
        assert json.loads(hit.body)["data"]["sql"] == _WRITTEN
    assert len(served.state.federation_engine.statements) == 1


# What Cypher answers: PostgreSQL's JSON of what openCypher's own form does not reach, and
# openCypher's form (REQ-2173) of every other value.
_CYPHER_WRITTEN = [
    {**_WRITTEN[0], "clock": "01:02:03.5+02:00"},
    {**_WRITTEN[1], "tz": "9999-12-31T23:00-05:00", "clock": "00:00-05:30"},
    {**_WRITTEN[2], "clock": "23:59:59Z"},
    {**_WRITTEN[3], "tz": "2026-01-01T12:00:00.5-05:00", "clock": "12:00Z"},
]


async def test_cypher_over_http_writes_a_date_past_the_calendar_as_postgresqls_json(served):
    answer = await _cypher(cached=False)
    assert json.loads(answer.body)["rows"] == _CYPHER_WRITTEN


async def test_a_cached_cypher_answer_writes_what_its_miss_wrote(served):
    miss = await _cypher(cached=True)
    assert miss.headers["X-Provisa-Cache"] == "MISS"
    assert json.loads(miss.body)["rows"] == _CYPHER_WRITTEN
    for _ in range(2):
        hit = await _cypher(cached=True)
        assert hit.headers["X-Provisa-Cache"] == "HIT"
        assert json.loads(hit.body)["rows"] == _CYPHER_WRITTEN
    assert len(served.state.federation_engine.statements) == 1


async def test_a_nested_temporal_is_written_as_a_top_level_one_is():
    from provisa.api.json_response import dumps

    values = [_read("timestamptz", text[2]) for text, _, _ in _ROWS]
    written = [row["tz"] for row in _WRITTEN]
    assert json.loads(dumps({"a": values, "b": {"c": values}})) == {
        "a": written,
        "b": {"c": written},
    }
    assert list(json.loads(dumps({v: 1 for v in (values[0], values[3])}))) == [
        written[0],
        written[3],
    ]
