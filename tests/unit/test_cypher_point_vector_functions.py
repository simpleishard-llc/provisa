# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c1f-93a4-4d28-8f6d-2b71c9e4a035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Neo4j's point.distance, point.withinBBox and vector.similarity.cosine / .euclidean, and the
points they read: the Cypher manual's own examples and rules (functions/spatial,
functions/vector, values-and-types/spatial), answered on DuckDB, and rendered for PostgreSQL and
Trino with none of the IR's names left. Each was refused as an unknown function."""

# Requirements: REQ-802, REQ-2167

from __future__ import annotations

import asyncio
import math

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.spatial import Point
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherMistake, CypherTranslateError
from provisa.transpiler.transpile import transpile, transpile_to_trino
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_ROUTE = (
    "CREATE (copenhagen:TrainStation {latitude: 55.672874, longitude: 12.564590, "
    "city: 'Copenhagen'}), (malmo:Office {latitude: 55.611784, longitude: 12.994341, "
    "city: 'Malmo'}), (copenhagen)-[:TRAVEL_ROUTE]->(malmo)"
)


def _value(monkeypatch, expression: str, **params):
    [row] = Session(monkeypatch, {}).run(f"RETURN {expression} AS v", **params)
    return row["v"]


# -- point() ------------------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("written", "point"),
    [
        ("{longitude: 56.7, latitude: 12.78}", Point(4326, (56.7, 12.78))),
        ("{x: 2.3, y: 4.5, crs: 'WGS-84'}", Point(4326, (2.3, 4.5))),
        ("{longitude: 56.7, latitude: 12.78, height: 8}", Point(4979, (56.7, 12.78, 8.0))),
        ("{longitude: 56.7, latitude: 12.78, z: 8}", Point(4979, (56.7, 12.78, 8.0))),
        ("{x: 2.3, y: 4.5}", Point(7203, (2.3, 4.5))),
        ("{x: 2.3, y: 4.5, z: 2}", Point(9157, (2.3, 4.5, 2.0))),
        ("{x: 2.3, y: 4.5, z: 2, srid: 4979}", Point(4979, (2.3, 4.5, 2.0))),
        # A longitude past the 180th meridian is the same place within it.
        ("{longitude: 190, latitude: 1}", Point(4326, (-170.0, 1.0))),
        ("{longitude: -190, latitude: 1}", Point(4326, (170.0, 1.0))),
        ("{longitude: 540, latitude: 1}", Point(4326, (180.0, 1.0))),
        ("{longitude: -180, latitude: -90}", Point(4326, (-180.0, -90.0))),
    ],
)
def test_a_point_of_its_map(monkeypatch, written, point):
    assert _value(monkeypatch, f"point({written})") == point


@pytest.mark.parametrize(
    "written",
    ["null", "{x: 1, y: null}", "{longitude: null, latitude: 2}", "{x: 1, y: 2, z: null}"],
)
def test_a_point_of_a_null_is_null(monkeypatch, written):
    assert _value(monkeypatch, f"point({written})") is None


def test_a_point_of_a_node_s_properties(monkeypatch):
    s = Session(monkeypatch, {})
    s.run("CREATE (:Office {name: 'a', longitude: 12.994341, latitude: 55.611784})")
    s.run("CREATE (:Office {name: 'b', longitude: 200.0})")
    rows = s.run(
        "MATCH (p:Office) RETURN point({longitude: p.longitude, latitude: p.latitude}) AS v "
        "ORDER BY p.name"
    )
    assert rows == [{"v": Point(4326, (12.994341, 55.611784))}, {"v": None}]


@pytest.mark.parametrize(
    "written",
    [
        "{x: 1}",
        "{latitude: 1}",
        "{x: 1, y: 2, crs: 'mars'}",
        "{x: 1, y: 2, srid: 1}",
        "{x: 1, y: 2, srid: 7203, crs: 'cartesian'}",
        "{x: 1, y: 2, crs: 'cartesian-3d'}",
        "{x: 1, y: 2, z: 3, crs: 'wgs-84'}",
        "{longitude: 1, latitude: 2, crs: 'cartesian'}",
        "{longitude: 1, latitude: 91}",
        "{longitude: 1, latitude: -90.5}",
        "{x: 1, y: 2, crs: $crs}",
    ],
)
def test_a_point_neo4j_refuses_is_refused(monkeypatch, written):
    with pytest.raises(CypherTranslateError):
        _value(monkeypatch, f"point({written})", **({"crs": "cartesian"} if "$" in written else {}))


def test_a_computed_latitude_past_a_pole_is_refused(monkeypatch):
    with pytest.raises(Exception, match="latitude"):
        _value(monkeypatch, "point({longitude: 1, latitude: $lat})", lat=91.0)
    held = _value(monkeypatch, "point({longitude: $lon, latitude: $lat})", lat=90.0, lon=190.0)
    assert held == Point(4326, (-170.0, 90.0))


# -- point.distance ------------------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("a", "b", "metres"),
    [
        ("{x: 2.3, y: 4.5, crs: 'cartesian'}", "{x: 1.1, y: 5.4, crs: 'cartesian'}", 1.5),
        (
            "{longitude: 12.78, latitude: 56.7, height: 100}",
            "{latitude: 56.71, longitude: 12.79, height: 100}",
            1269.9148706779097,
        ),
        ("{x: 0, y: 0, z: 0}", "{x: 2, y: 3, z: 6}", 7.0),
        ("{longitude: 5, latitude: 5}", "{longitude: 5, latitude: 5}", 0.0),
        # Half way round, where rounding takes the haversine past 1.
        ("{longitude: 0, latitude: 0}", "{longitude: 180, latitude: 0}", math.pi * 6378140.0),
        (
            "{longitude: 33, latitude: 27.3}",
            "{longitude: -147, latitude: -27.3}",
            math.pi * 6378140,
        ),
        # The height's own part, over no ground.
        (
            "{longitude: 5, latitude: 5, height: 10}",
            "{longitude: 5, latitude: 5, height: 30}",
            20.0,
        ),
    ],
)
def test_a_distance(monkeypatch, a, b, metres):
    found = _value(monkeypatch, f"point.distance(point({a}), point({b}))")
    assert found == pytest.approx(metres, rel=1e-9)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("null", "point({longitude: 56.7, latitude: 12.78})"),
        ("point({longitude: 56.7, latitude: 12.78})", "null"),
        ("null", "null"),
        ("point(null)", "point({x: 1, y: 2})"),
        ("point({x: 3, y: 0})", "point({x: 0, y: 4, z: 1})"),
        ("point({x: 3, y: 0})", "point({longitude: 3, latitude: 0})"),
    ],
)
def test_no_distance_of_a_null_or_across_reference_systems(monkeypatch, a, b):
    assert _value(monkeypatch, f"point.distance({a}, {b})") is None


def test_the_distance_between_two_nodes(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(_ROUTE)
    assert s.run(
        "MATCH (t:TrainStation)-[:TRAVEL_ROUTE]->(o:Office) "
        "WITH point({longitude: t.longitude, latitude: t.latitude}) AS trainPoint, "
        "point({longitude: o.longitude, latitude: o.latitude}) AS officePoint "
        "RETURN round(point.distance(trainPoint, officePoint)) AS travelDistance"
    ) == [{"travelDistance": 27842.0}]


def test_a_3d_point_read_down_to_2d(monkeypatch):
    s = Session(monkeypatch, {})
    assert s.run(
        "WITH point({x: 3, y: 0}) AS p2d, point({x: 0, y: 4, z: 1}) AS p3d "
        "RETURN point.distance(p2d, p3d) AS bad, "
        "point.distance(p2d, point({x: p3d.x, y: p3d.y})) AS good"
    ) == [{"bad": None, "good": 5.0}]


def test_a_distance_of_the_client_s_points(monkeypatch):
    found = _value(
        monkeypatch,
        "point.distance($a, $b)",
        a=Point(7203, (2.3, 4.5)),
        b=Point(7203, (1.1, 5.4)),
    )
    assert found == pytest.approx(1.5)


def test_a_point_a_session_s_node_holds(monkeypatch):
    s = Session(monkeypatch, {})
    s.run("CREATE (:Spot {n: 1, loc: point({x: 3, y: 4})})")
    s.run("CREATE (:Spot {n: 2, loc: point({longitude: 12.78, latitude: 56.7, height: 100})})")
    s.run("CREATE (:Spot {n: 3})")
    assert s.run(
        "MATCH (s:Spot) RETURN point.distance(s.loc, point({x: 0, y: 0})) AS d, "
        "point.withinBBox(s.loc, s.loc, s.loc) AS w ORDER BY s.n"
    ) == [{"d": 5.0, "w": True}, {"d": None, "w": True}, {"d": None, "w": None}]
    [row] = s.run(
        "MATCH (s:Spot {n: 2}) RETURN point.distance(s.loc, "
        "point({longitude: 12.79, latitude: 56.71, height: 100})) AS d"
    )
    assert row["d"] == pytest.approx(1269.9148706779097, rel=1e-9)


_PARTS = "x", "y", "z", "longitude", "latitude", "height", "srid", "crs"
_FLAT = dict(zip(_PARTS, (3.0, 4.0, None, 3.0, 4.0, None, 7203, "cartesian")))
_RAISED = dict(zip(_PARTS, (12.78, 56.7, 100.0, 12.78, 56.7, 100.0, 4979, "wgs-84-3d")))


@pytest.mark.parametrize(
    ("matched", "held"),
    [
        ("MATCH (s:Spot)", "s.loc"),
        ("MATCH (s)", "s.loc"),
        ("MATCH (s:Spot) WITH s", "s.loc"),
        ("MATCH (s:Spot) WITH s, s.loc AS l", "l"),
        ("MATCH (s:Spot) WITH s, s.loc AS k WITH s, k AS l", "l"),
    ],
)
def test_the_parts_of_a_point_a_session_s_node_holds(monkeypatch, matched, held):
    s = Session(monkeypatch, {})
    s.run("CREATE (:Spot {n: 1, loc: point({x: 3, y: 4})})")
    s.run("CREATE (:Spot {n: 2, loc: point({longitude: 12.78, latitude: 56.7, height: 100})})")
    parts = ", ".join(f"{held}.{p} AS {p}" for p in _PARTS)
    assert s.run(f"{matched} RETURN {parts} ORDER BY s.n") == [_FLAT, _RAISED]
    rows = s.run(
        f"{matched} RETURN point.distance({held}, point({{x: 0, y: 0}})) AS d ORDER BY s.n"
    )
    assert rows == [{"d": 5.0}, {"d": None}]


def test_a_distance_of_written_points_reads_only_their_reference_system():
    sql = _semantic("point.distance(point({x: $n, y: 1}), point({x: 2, y: $n}))")
    assert "ASIN" not in sql.upper(), sql


def test_a_write_s_where_reads_columns_named_as_a_point_s_parts(monkeypatch):
    columns = {"id": "INTEGER", "x": "DOUBLE", "y": "DOUBLE"}
    s = Session(monkeypatch, {"Spot": (columns, "(1, 3, 4), (2, 6, 8)")})
    asyncio.run(s.write("MATCH (n:Spot) WHERE n.x > 5 SET n.y = 0", {}))
    held = s.duck.execute("SELECT id, y FROM s.spot ORDER BY id").fetchall()
    assert held == [(1, 4.0), (2, 0.0)]


def test_a_similarity_of_a_map_s_lists(monkeypatch):
    rows = Session(monkeypatch, {}).run(
        "UNWIND $rows AS m RETURN vector.similarity.cosine(m.v, $like) AS c",
        rows=[{"v": [1, 2]}, {"v": [2, -1]}],
        like=[2, 4],
    )
    assert [r["c"] for r in rows] == [1.0, 0.5]


def test_a_distance_inside_a_list(monkeypatch):
    found = _value(
        monkeypatch,
        "[p IN [point({x: 3, y: 4}), point({x: 6, y: 8})] | point.distance(p, point({x: 0, y: 0}))]",
    )
    assert found == [5.0, 10.0]


def test_a_distance_is_a_number_filtered_ordered_and_divided(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(
        "CREATE (:Spot {n: 1, x: 3, y: 4}), (:Spot {n: 2, x: 6, y: 8}), (:Spot {n: 3, x: 0, y: 1})"
    )
    assert s.run(
        "MATCH (s:Spot) WITH s, point.distance(point({x: s.x, y: s.y}), point({x: 0, y: 0})) AS d "
        "WHERE d > 2 RETURN s.n AS n, d / 4 AS q ORDER BY d DESC"
    ) == [{"n": 2, "q": 2.5}, {"n": 1, "q": 1.25}]


# -- point.withinBBox ---------------------------------------------------------------------------- #

_CARTESIAN = ("{x: 0, y: 0}", "{x: 10, y: 10}")
_MERIDIAN_0 = ("{longitude: -1, latitude: 60}", "{longitude: 1, latitude: 66}")
_MERIDIAN_180 = ("{longitude: 179, latitude: 60}", "{longitude: -179, latitude: 66}")


@pytest.mark.parametrize(
    ("point", "box", "within"),
    [
        ("{x: 5, y: 5}", _CARTESIAN, True),
        ("{x: 0, y: 10}", _CARTESIAN, True),
        ("{x: 11, y: 5}", _CARTESIAN, False),
        ("{x: 5, y: 5}", _CARTESIAN[::-1], False),
        ("{x: 1, y: 1, z: 1}", ("{x: 0, y: 0, z: 0}", "{x: 2, y: 2, z: 2}"), True),
        ("{x: 1, y: 1, z: 3}", ("{x: 0, y: 0, z: 0}", "{x: 2, y: 2, z: 2}"), False),
        *(
            (f"{{longitude: {lon}, latitude: 63}}", _MERIDIAN_0, within)
            for lon, within in [(-1.5, False), (-1, True), (0, True), (1, True), (1.5, False)]
        ),
        *(
            (f"{{longitude: {lon}, latitude: 63}}", _MERIDIAN_180, within)
            for lon, within in [
                (178.5, False),
                (179, True),
                (180, True),
                (-179.5, True),
                (-179, True),
                (-178.5, False),
            ]
        ),
        ("{longitude: 0, latitude: 67}", _MERIDIAN_0, False),
        # The corners' longitudes the other way round: the box is the rest of the world.
        (
            "{longitude: 100, latitude: 63}",
            ("{longitude: 1, latitude: 60}", "{longitude: -1, latitude: 66}"),
            True,
        ),
        # A lower left north of the upper right: no box at all.
        ("{longitude: 0, latitude: 63}", _MERIDIAN_0[::-1], False),
        (
            "{longitude: 180, latitude: 63, height: 5}",
            (
                "{longitude: 179, latitude: 60, height: 6}",
                "{longitude: -179, latitude: 66, height: 9}",
            ),
            False,
        ),
    ],
)
def test_within_a_box(monkeypatch, point, box, within):
    low, high = box
    found = _value(monkeypatch, f"point.withinBBox(point({point}), point({low}), point({high}))")
    assert found is within


@pytest.mark.parametrize(
    "args",
    [
        "null, point({x: 0, y: 0}), point({x: 1, y: 1})",
        "point({x: 9, y: 9}), null, point({x: 1, y: 1})",
        "point({x: 9, y: 9}), point({x: 0, y: 0}), null",
        "point({x: 9, y: 9}), point({x: 0, y: 0}), point({x: 1, y: 1, z: 1})",
        "point({x: 9, y: 9}), point({longitude: 0, latitude: 0}), point({x: 1, y: 1})",
        "point({longitude: 0, latitude: 0}), point({x: 0, y: 0}), point({x: 1, y: 1})",
    ],
)
def test_no_box_of_a_null_or_across_reference_systems(monkeypatch, args):
    assert _value(monkeypatch, f"point.withinBBox({args})") is None


def test_the_nodes_within_a_box(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(_ROUTE)
    assert s.run(
        "WITH point({longitude: 12.53, latitude: 55.66}) AS lowerLeft, "
        "point({longitude: 12.614, latitude: 55.70}) AS upperRight "
        "MATCH (t:TrainStation) WHERE point.withinBBox(point({longitude: t.longitude, "
        "latitude: t.latitude}), lowerLeft, upperRight) RETURN count(t) AS c"
    ) == [{"c": 1}]


# -- vector.similarity --------------------------------------------------------------------------- #


def test_the_nearest_vectors(monkeypatch):
    s = Session(monkeypatch, {})
    s.run(
        "CREATE (:Node {id: 1, vector: [1.0, 4.0, 2.0]}), (:Node {id: 2, vector: "
        "[3.0, -2.0, 1.0]}), (:Node {id: 3, vector: [2.0, 8.0, 3.0]})"
    )
    assert s.run(
        "MATCH (node:Node) WITH node, vector.similarity.euclidean($query, node.vector) AS score "
        "RETURN node.id AS id, score ORDER BY score DESCENDING LIMIT 2",
        query=[4.0, 5.0, 6.0],
    ) == [{"id": 3, "score": 0.043478261679410934}, {"id": 1, "score": 0.03703703731298447}]


@pytest.mark.parametrize(
    ("a", "b", "score"),
    [
        ("[1, 0]", "[1, 0]", 1.0),
        ("[1, 0]", "[0, 1]", 0.5),
        ("[1, 0]", "[-1, 0]", 0.0),
        ("[1, 2]", "[2.0, 4]", 1.0),
        ("[1.0, 1.0]", "[1, 0]", (1 + math.sqrt(0.5)) / 2),
    ],
)
def test_a_cosine_similarity(monkeypatch, a, b, score):
    found = _value(monkeypatch, f"vector.similarity.cosine({a}, {b})")
    assert found == pytest.approx(score, abs=1e-7)
    assert 0.0 <= found <= 1.0


def test_a_similarity_of_the_client_s_lists(monkeypatch):
    assert _value(monkeypatch, "vector.similarity.cosine($a, $b)", a=[1, 0], b=[0, 1]) == 0.5


def test_a_similarity_inside_a_list(monkeypatch):
    found = _value(monkeypatch, "[v IN [[1, 0], [0, 1]] | vector.similarity.cosine(v, [1, 0])]")
    assert found == [1.0, 0.5]


@pytest.mark.parametrize("function", ["cosine", "euclidean"])
@pytest.mark.parametrize("args", ["null, [1, 2]", "[1, 2], null", "null, null"])
def test_a_similarity_of_a_null_is_null(monkeypatch, function, args):
    assert _value(monkeypatch, f"vector.similarity.{function}({args})") is None


@pytest.mark.parametrize(
    ("call", "reason"),
    [
        ("cosine($a, [1, 2])", "same number of dimensions"),
        ("euclidean($a, [1, 2])", "same number of dimensions"),
        ("cosine($a, [0, 0, 0])", "not a valid vector"),
        ("cosine($a, [1, null, 2])", "not a valid vector"),
        ("euclidean($a, [1, null, 2])", "not a valid vector"),
        ("euclidean([], [])", "not a valid vector"),
    ],
)
def test_a_vector_neo4j_refuses_is_refused(monkeypatch, call, reason):
    given = {"a": [1.0, 2.0, 3.0]} if "$a" in call else {}
    with pytest.raises(Exception, match=reason):
        _value(monkeypatch, f"vector.similarity.{call}", **given)


def test_the_zero_vector_is_a_euclidean_one(monkeypatch):
    assert _value(monkeypatch, "vector.similarity.euclidean([0, 0], [0, 0])") == 1.0


# -- calls no such function takes ---------------------------------------------------------------- #


@pytest.mark.parametrize(
    "call",
    [
        "point.distance(point({x: 1, y: 2}))",
        "point.distance('a', point({x: 1, y: 2}))",
        "point.distance([1, 2], point({x: 1, y: 2}))",
        "point.withinBBox(point({x: 1, y: 2}), point({x: 1, y: 2}))",
        "vector.similarity.cosine([1, 2])",
        "vector.similarity.cosine('a', [1, 2])",
        "vector.similarity.euclidean(3, [1, 2])",
    ],
)
def test_a_call_of_other_arguments_is_refused(monkeypatch, call):
    with pytest.raises(CypherTranslateError):
        _value(monkeypatch, call)


@pytest.mark.parametrize("name", ["point.bogus", "vector.similarity.nope"])
def test_a_name_neo4j_s_namespaces_do_not_hold_is_unknown(name):
    with pytest.raises(CypherMistake, match=f"Unknown function '{name}'"):
        parse_cypher(f"RETURN {name}(1) AS v")


def test_a_command_of_the_org_s_own_vector_namespace_is_left_to_its_binding():
    parse_cypher("RETURN vector.mine(1) AS v")


# -- the other engines --------------------------------------------------------------------------- #

_IR_NAMES = frozenset({"ELEMENT_AT", "SEQUENCE", "TYPE_REFUSED"})
_CALLS = [
    "point.distance($a, $b)",
    "point.withinBBox($a, $b, $b)",
    "vector.similarity.cosine($u, $v)",
    "vector.similarity.euclidean($u, $v)",
    "point({longitude: $n, latitude: $n})",
]
_GIVEN = {
    "a": Point(4326, (1.0, 2.0)),
    "b": Point(4326, (3.0, 4.0)),
    "u": [1.0, 2.0],
    "v": [2.0, 1.0],
    "n": 1.0,
}


def _semantic(call: str) -> str:
    given = {k: v for k, v in _GIVEN.items() if f"${k}" in call}
    ast, _, _ = cypher_to_sql(
        parse_cypher(f"RETURN {call} AS v"), CypherLabelMap(nodes={}, relationships={}), given
    )
    return ast.sql(dialect="postgres")


@pytest.mark.parametrize("call", _CALLS)
def test_each_is_postgres_s_own_sql(call):
    sql = transpile(_semantic(call), "postgres", generated=False)
    tree = sqlglot.parse_one(sql, read="postgres")
    assert not {n.name.upper() for n in tree.find_all(exp.Anonymous)} & _IR_NAMES, sql
    assert not list(tree.find_all(exp.Lambda, exp.Transform, exp.Reduce)), sql


@pytest.mark.parametrize("call", _CALLS)
def test_each_is_trino_s_own_sql(call):
    sql = transpile_to_trino(_semantic(call), generated=False)
    sqlglot.parse_one(sql, read="trino")
    assert "TYPE_REFUSED" not in sql.upper(), sql
