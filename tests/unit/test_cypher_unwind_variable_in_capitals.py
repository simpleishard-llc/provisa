# Copyright (c) 2026 Kenneth Stott
# Canary: 26e7c470-e871-482d-b301-5bd14b3ff94f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A variable an UNWIND binds answers the same however it is capitalised (REQ-345, REQ-347), on the
PostgreSQL engine, which folds a name written without quotes: ``UNWIND $rows AS aRow`` was refused
there ("column _uw0.aRow does not exist"), where ``row`` answered. So is a list a WITH names in
capitals and an UNWIND reads. Each over HTTP and Bolt, over a launch on PostgreSQL;
tests/integration/test_cypher_list_map_engines.py asks the same of DuckDB and Trino."""

# Requirements: REQ-345, REQ-347

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_cypher_in_list_parameter_pg_engine import (  # noqa: F401 -- fixtures
    postgres,
    rides_database,
    server,
)
from tests.unit.test_cypher_unwind_rows_of_maps import _http as _asked
from tests.unit.test_cypher_unwind_rows_of_maps import _literal, _wrong

pytestmark = pytest.mark.unit

_ROWS: list[dict[str, Any]] = [{"k": 1, "n": "a", "l": [1, 2]}, {"k": 2, "n": "b", "l": [3]}]

#: What follows an UNWIND of _ROWS ``AS aRow``, and its rows.
_OF_MAPS: list[tuple[str, list[dict[str, Any]]]] = [
    ("RETURN aRow ORDER BY aRow.k", [{"aRow": r} for r in _ROWS]),
    ("RETURN aRow.k ORDER BY aRow.k", [{"aRow.k": 1}, {"aRow.k": 2}]),
    ("RETURN aRow.k + 1 AS k, aRow['n'] AS n ORDER BY k", [{"k": 2, "n": "a"}, {"k": 3, "n": "b"}]),
    (
        "RETURN aRow{.k, .n} AS m ORDER BY aRow.k",
        [{"m": {"k": 1, "n": "a"}}, {"m": {"k": 2, "n": "b"}}],
    ),
    ("RETURN count(aRow) AS c, max(aRow.k) AS m", [{"c": 2, "m": 2}]),
    ("RETURN aRow.k AS k, count(*) AS c ORDER BY k", [{"k": 1, "c": 1}, {"k": 2, "c": 1}]),
    ("WITH aRow WHERE aRow.k = 2 RETURN aRow.n AS n", [{"n": "b"}]),
    ("WITH aRow AS bRow RETURN bRow.k AS k ORDER BY k", [{"k": 1}, {"k": 2}]),
    ("WITH aRow.k AS aKey RETURN aKey ORDER BY aKey", [{"aKey": 1}, {"aKey": 2}]),
    ("WITH aRow.k AS aKey WHERE aKey > 1 RETURN count(aKey) AS c", [{"c": 1}]),
    ("UNWIND aRow.l AS anItem RETURN anItem ORDER BY anItem", [{"anItem": i} for i in (1, 2, 3)]),
    (
        "WITH collect(aRow) AS someRows UNWIND someRows AS bRow RETURN bRow.k AS k ORDER BY k",
        [{"k": 1}, {"k": 2}],
    ),
    (
        "MATCH (t:Trips {id: aRow.k}) RETURN t.id AS id, aRow.n AS n ORDER BY id",
        [{"id": 1, "n": "a"}, {"id": 2, "n": "b"}],
    ),
    (
        "MATCH (t:Trips)-[]->(r:Rides) WHERE t.id = aRow.k RETURN r.id AS id, aRow.n AS n ORDER BY id",
        [{"id": 1, "n": "a"}, {"id": 2, "n": "b"}],
    ),
]

#: Statements that unwind a list of values, of lists or of nodes.
_OF_VALUES: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = [
    ("UNWIND $ids AS anId RETURN anId ORDER BY anId", {"ids": [2, 1]}, [{"anId": 1}, {"anId": 2}]),
    ("UNWIND [1, 2, 2] AS anId RETURN DISTINCT anId ORDER BY anId", {}, [{"anId": 1}, {"anId": 2}]),
    (
        "WITH [1, 2, 3] AS aList UNWIND aList AS anItem RETURN anItem ORDER BY anItem",
        {},
        [{"anItem": 1}, {"anItem": 2}, {"anItem": 3}],
    ),
    (
        "UNWIND $ids AS anId MATCH (t:Trips) WHERE t.id = anId RETURN t.id AS id ORDER BY id",
        {"ids": [1, 2]},
        [{"id": 1}, {"id": 2}],
    ),
    (
        "MATCH (t:Trips) WITH collect(t) AS someTrips UNWIND someTrips AS aTrip "
        "RETURN aTrip.id AS id ORDER BY id",
        {},
        [{"id": 1}, {"id": 2}, {"id": 3}],
    ),
    (
        "MATCH (t:Trips) WITH collect(t) AS someTrips UNWIND someTrips AS aTrip "
        "WITH aTrip WHERE aTrip.id > 1 RETURN aTrip.id AS id, labels(aTrip) AS l, "
        "properties(aTrip).id AS p ORDER BY id",
        {},
        [{"id": 2, "l": ["Sales:Trips"], "p": 2}, {"id": 3, "l": ["Sales:Trips"], "p": 3}],
    ),
]


@pytest.mark.parametrize("written", [False, True], ids=["parameter", "literal"])
@pytest.mark.parametrize(("rest", "expected"), _OF_MAPS, ids=[rest for rest, _ in _OF_MAPS])
def test_a_row_of_a_map_is_read_by_its_name(server, rest, expected, written):  # noqa: F811
    said, given = (_literal(_ROWS), {}) if written else ("$rows", {"rows": _ROWS})
    assert not _wrong(server, [(f"UNWIND {said} AS aRow {rest}", given, expected)])


@pytest.mark.parametrize(
    ("query", "given", "expected"), _OF_VALUES, ids=[query for query, _, _ in _OF_VALUES]
)
def test_an_item_of_a_list_is_read_by_its_name(server, query, given, expected):  # noqa: F811
    assert not _wrong(server, [(query, given, expected)])


@pytest.mark.parametrize("written", [False, True], ids=["parameter", "literal"])
def test_rows_are_upserted_by_a_variable_in_capitals(server, written):  # noqa: F811
    """A MERGE makes each node once and sets it again, as in Neo4j."""

    def upsert(rows: list[dict[str, Any]]) -> Any:
        said, given = (_literal(rows), {}) if written else ("$rows", {"rows": rows})
        merged = f"UNWIND {said} AS aRow MERGE (s:Scratch {{n: aRow.k}}) SET s.name = aRow.n"
        return _asked(server, f"{merged} RETURN s.n AS n, s.name AS name ORDER BY n", given)

    def held(server: WorkerBoot) -> Any:
        return _asked(server, "MATCH (s:Scratch) RETURN s.n AS n, s.name AS name ORDER BY n", {})

    try:
        first = [{"n": 1, "name": "a"}, {"n": 2, "name": "b"}]
        assert upsert([{"k": 1, "n": "a"}, {"k": 2, "n": "b"}]) == first
        assert held(server) == first
        assert upsert([{"k": 2, "n": "c"}, {"k": 3, "n": "d"}]) == [
            {"n": 2, "name": "c"},
            {"n": 3, "name": "d"},
        ]
        assert held(server) == [
            {"n": 1, "name": "a"},
            {"n": 2, "name": "c"},
            {"n": 3, "name": "d"},
        ]
    finally:
        _asked(server, "MATCH (s:Scratch) DETACH DELETE s", {})


def test_a_model_node_is_set_by_a_variable_in_capitals(server):  # noqa: F811
    rows = [{"k": 1, "n": "a"}, {"k": 2, "n": "b"}]
    setting = "UNWIND $rows AS aRow MATCH (t:Trips) WHERE t.id = aRow.k SET t.noted = aRow.n"
    noted = "MATCH (t:Trips) WHERE t.noted IS NOT NULL RETURN t.id AS id, t.noted AS n ORDER BY id"
    try:
        answered = _asked(server, setting, {"rows": rows})
        assert isinstance(answered, list), json.dumps(answered)
        assert _asked(server, noted, {}) == [{"id": 1, "n": "a"}, {"id": 2, "n": "b"}]
    finally:
        _asked(server, "MATCH (t:Trips) REMOVE t.noted", {})
