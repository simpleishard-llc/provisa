# Copyright (c) 2026 Kenneth Stott
# Canary: 70a11c62-2d71-4ef4-bb33-953dd1e32663
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher point as a value of its own (Bolt's Point2D and Point3D): its coordinate reference
system (SRID: 7203 cartesian, 9157 cartesian 3D, 4326 WGS-84, 4979 WGS-84 3D) and coordinates.
The engine holds one as a list of doubles, its SRID first: [srid, x, y] or [srid, x, y, z]."""

# Requirements: REQ-802

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from sqlglot import exp

from provisa.gql.expr_ast import CypherExpr, Literal, MapLiteral, Unary
from provisa.gql.translator_types import CypherTranslateError

#: The kind a point has among the kinds of values the translator tracks (temporal.kind_of).
POINT = "point"
#: The engine type a point is held as.
SQL_TYPE = "DOUBLE[]"

_GEOGRAPHIC = (4326, 4979)
_THREE_DIMENSIONAL = (9157, 4979)
#: The radius of the sphere Neo4j measures a WGS-84 distance on.
_EARTH_RADIUS_METRES = 6378140
_CRS = {7203: "cartesian", 9157: "cartesian-3d", 4326: "wgs-84", 4979: "wgs-84-3d"}
_SRID_OF_CRS = {name: srid for srid, name in _CRS.items()}
# A property of a point -> its place in the engine's list (1-based, the SRID first).
_COORDINATES = {"x": 2, "y": 3, "z": 4, "longitude": 2, "latitude": 3, "height": 4}
#: Every property a point has.
PARTS = frozenset({*_COORDINATES, "srid", "crs"})


@dataclass(frozen=True)
class Point:
    srid: int
    coordinates: tuple[float, ...]

    def as_map(self) -> dict:
        """The point as a JSON answer writes it: its SRID and named coordinates."""
        names = ("longitude", "latitude", "height") if self.srid in _GEOGRAPHIC else "xyz"
        return {"srid": self.srid, **dict(zip(names, self.coordinates))}


def _number(value: exp.Expression) -> exp.Expression:
    return exp.Cast(this=value, to=exp.DataType.build("DOUBLE"))


def _null_point() -> exp.Expression:
    return exp.Cast(this=exp.Null(), to=exp.DataType.build(SQL_TYPE))


def _is_null(expr: CypherExpr) -> bool:
    return isinstance(expr, Literal) and expr.kind == "null"


def _written(expr: CypherExpr) -> float | None:
    """The number a coordinate is written as, None for one the query computes."""
    if isinstance(expr, Unary) and expr.op == "-":
        inner = _written(expr.operand)
        return None if inner is None else -inner
    if isinstance(expr, Literal) and expr.kind == "number":
        return float(expr.value)  # type: ignore[arg-type]
    return None


def constructed(
    args: list[CypherExpr], lower: Callable[[CypherExpr], exp.Expression]
) -> exp.Expression:
    """point({x, y[, z]}) or point({longitude, latitude[, height]}), with an optional crs or
    srid: the engine's list for it; null where a coordinate is null, as point(null) is. A
    longitude past the 180th meridian is the same place within it, and a latitude past a pole is
    refused."""
    if len(args) == 1 and _is_null(args[0]):
        return _null_point()
    if len(args) != 1 or not isinstance(args[0], MapLiteral):
        raise CypherTranslateError("point() takes one map of coordinates")
    entries = dict(args[0].entries)
    planar = "x" in entries and "y" in entries
    named = not planar and ("longitude" in entries or "latitude" in entries)
    first, second = ("longitude", "latitude") if named else ("x", "y")
    if first not in entries or second not in entries:
        raise CypherTranslateError(f"point() needs {first} and {second}")
    given = [entries[first], entries[second]]
    # A point of longitude and latitude has its height as z or as height.
    third = entries.get("z", entries.get("height") if named else None)
    if third is not None:
        given.append(third)
    if any(_is_null(v) for v in given):
        return _null_point()
    srid = _srid(entries, named, len(given))
    coordinates = [_number(lower(v)) for v in given]
    absent = [
        exp.Is(this=c.copy(), expression=exp.Null())
        for v, c in zip(given, coordinates, strict=True)
        if _written(v) is None
    ]
    ifs = [exp.If(this=exp.or_(*absent), true=_null_point())] if absent else []
    if srid in _GEOGRAPHIC:
        coordinates[0] = _longitude(given[0], coordinates[0])
        past = _past_a_pole(given[1], coordinates[1])
        if past is not None:
            ifs.append(past)
    held = exp.Array(
        value_constructor=False,
        expressions=[_number(exp.Literal.number(srid)), *coordinates],
    )
    return exp.Case(ifs=ifs, default=held) if ifs else held


def _srid(entries: dict[str, CypherExpr], geographic: bool, dimensions: int) -> int:
    """The reference system the map names by its srid or its crs, else its coordinates' own."""
    named, crs = entries.get("srid"), entries.get("crs")
    if named is not None and crs is not None:
        raise CypherTranslateError("point() takes a crs or a srid, not both")
    if named is not None:
        srid = _written(named)
        if srid not in _CRS:
            raise CypherTranslateError(
                f"point() takes a srid written in the statement, one of {sorted(_CRS)}"
            )
        srid = int(srid)
    elif crs is not None:
        if not (isinstance(crs, Literal) and crs.kind == "string"):
            raise CypherTranslateError(
                f"point() takes a crs written in the statement, one of {sorted(_SRID_OF_CRS)}"
            )
        if str(crs.value).lower() not in _SRID_OF_CRS:
            raise CypherTranslateError(f"Unknown coordinate reference system {crs.value!r}")
        srid = _SRID_OF_CRS[str(crs.value).lower()]
    elif geographic:
        return _GEOGRAPHIC[dimensions == 3]
    else:
        return 9157 if dimensions == 3 else 7203
    if geographic and srid not in _GEOGRAPHIC:
        raise CypherTranslateError(f"A longitude and a latitude are no {_CRS[srid]} point")
    if dimensions != (3 if srid in _THREE_DIMENSIONAL else 2):
        raise CypherTranslateError(f"A {_CRS[srid]} point is not of {dimensions} coordinates")
    return srid


def _longitude(written: CypherExpr, value: exp.Expression) -> exp.Expression:
    """``value`` within -180 to 180: a whole number of turns nearer."""
    known = _written(written)
    if known is not None:
        turns = math.ceil((abs(known) - 180) / 360)
        if turns <= 0:
            return value
        return _number(exp.Literal.number(known - math.copysign(360 * turns, known)))
    past = exp.Paren(
        this=exp.Sub(this=_call("ABS", value.copy()), expression=exp.Literal.number(180))
    )
    turns_past = _call("CEIL", exp.Div(this=past, expression=exp.Literal.number(360)))
    back = exp.Mul(
        this=exp.Mul(this=_call("SIGN", value.copy()), expression=exp.Literal.number(360)),
        expression=turns_past,
    )
    return exp.Sub(this=value, expression=back)


def _past_a_pole(written: CypherExpr, value: exp.Expression) -> exp.If | None:
    """The refusal of a latitude outside -90 to 90: here where the statement writes it, else the
    engine's, for the row that holds it."""
    message = "point() takes a latitude of -90 to 90"
    known = _written(written)
    if known is None:
        beyond = exp.GT(this=_call("ABS", value.copy()), expression=exp.Literal.number(90))
        return exp.If(this=beyond, true=_call("type_refused", exp.Literal.string(message)))
    if abs(known) > 90:
        raise CypherTranslateError(f"{message}, not {known}")
    return None


def _call(name: str, *args: exp.Expression) -> exp.Anonymous:
    return exp.Anonymous(this=name, expressions=list(args))


def _at(point: exp.Expression, place: int) -> exp.Expression:
    return _call("element_at", point.copy(), exp.Literal.number(place))


def of_json(value: exp.Expression) -> exp.Expression:
    """The point a property held as JSON is (as_map's: a session node's, REQ-2176), as the
    engine's list for it; null for any other value."""

    def part(*names: str) -> exp.Expression:
        read = [
            _number(
                exp.Paren(
                    this=_call("JSON_EXTRACT_SCALAR", value.copy(), exp.Literal.string(f"$.{n}"))
                )
            )
            for n in names
        ]
        return exp.Coalesce(this=read[0], expressions=read[1:]) if read[1:] else read[0]

    held = exp.Array(
        value_constructor=False,
        expressions=[
            part("srid"),
            part("longitude", "x"),
            part("latitude", "y"),
            part("height", "z"),
        ],
    )
    is_point = exp.Not(this=exp.Is(this=part("srid"), expression=exp.Null()))
    return exp.Case(ifs=[exp.If(this=is_point, true=held)])


def _is_srid(point: exp.Expression, *srids: int) -> exp.Expression:
    return exp.In(this=_at(point, 1), expressions=[exp.Literal.number(s) for s in srids])


def _srid_written(point: exp.Expression) -> int | None:
    """The reference system of a point the statement writes (constructed), None for another."""
    held = point.args.get("default") if isinstance(point, exp.Case) else point
    if not isinstance(held, exp.Array) or not held.expressions:
        return None
    first = held.expressions[0]
    if isinstance(first, exp.Cast) and isinstance(first.this, exp.Literal):
        return int(first.this.this)
    return None


def distance(a: exp.Expression, b: exp.Expression) -> exp.Expression:
    """point.distance(a, b): the straight line between two cartesian points; in metres, the
    great circle (haversine) between two WGS-84 ones, at their average height and with the
    difference of their heights where they have one. Null where either is null or the two are of
    different reference systems."""

    def squared(value: exp.Expression) -> exp.Expression:
        return exp.Mul(this=exp.Paren(this=value), expression=exp.Paren(this=value.copy()))

    def apart(place: int) -> exp.Expression:
        return exp.Sub(this=_at(a, place), expression=_at(b, place))

    def root(*squares: exp.Expression) -> exp.Expression:
        total = squares[0]
        for more in squares[1:]:
            total = exp.Add(this=total, expression=more)
        return _call("SQRT", total)

    def half_sine(place: int) -> exp.Expression:
        angle = _call("RADIANS", exp.Paren(this=apart(place)))
        return squared(_call("SIN", exp.Div(this=angle, expression=exp.Literal.number(2))))

    def cosine(point: exp.Expression) -> exp.Expression:
        return _call("COS", _call("RADIANS", _at(point, 3)))

    def along(radius: exp.Expression) -> exp.Expression:
        haversine = exp.Add(
            this=half_sine(3),
            expression=exp.Mul(
                this=exp.Mul(this=cosine(a), expression=cosine(b)), expression=half_sine(2)
            ),
        )
        # Rounding takes it past 1 for two points half way round, which has no arc sine.
        within = _call("LEAST", _number(exp.Literal.number(1)), haversine)
        angle = exp.Mul(this=exp.Literal.number(2), expression=_call("ASIN", _call("SQRT", within)))
        return exp.Mul(this=radius, expression=angle)

    radius = _number(exp.Literal.number(_EARTH_RADIUS_METRES))
    average = exp.Div(
        this=exp.Paren(this=exp.Add(this=_at(a, 4), expression=_at(b, 4))),
        expression=exp.Literal.number(2),
    )
    raised = exp.Paren(this=exp.Add(this=radius.copy(), expression=average))
    by_srid = {
        7203: root(squared(apart(2)), squared(apart(3))),
        9157: root(squared(apart(2)), squared(apart(3)), squared(apart(4))),
        4326: along(radius),
        4979: root(squared(along(raised)), squared(apart(4))),
    }
    written = {_srid_written(a), _srid_written(b)} - {None}
    if len(written) > 1:
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("DOUBLE"))
    same = exp.EQ(this=_at(a, 1), expression=_at(b, 1))
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.and_(
                    same.copy(), exp.EQ(this=_at(a, 1), expression=exp.Literal.number(srid))
                ),
                true=value,
            )
            for srid, value in by_srid.items()
            if not written or srid in written
        ]
    )


def within_box(point: exp.Expression, low: exp.Expression, high: exp.Expression) -> exp.Expression:
    """point.withinBBox(point, lowerLeft, upperRight), its edges within it. Of WGS-84 points, a
    lower left east of the upper right is a box across the 180th meridian. Null where any is null
    or the three are not of one reference system."""

    def between(place: int) -> exp.Expression:
        return exp.Between(this=_at(point, place), low=_at(low, place), high=_at(high, place))

    across = exp.and_(
        _is_srid(point, *_GEOGRAPHIC), exp.GT(this=_at(low, 2), expression=_at(high, 2))
    )
    either_side = exp.or_(
        exp.LTE(this=_at(point, 2), expression=_at(high, 2)),
        exp.GTE(this=_at(point, 2), expression=_at(low, 2)),
    )
    flat = exp.and_(
        exp.or_(exp.and_(across, either_side), between(2)),
        between(3),
    )
    one_system = [exp.EQ(this=_at(point, 1), expression=_at(corner, 1)) for corner in (low, high)]
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.and_(*one_system, _is_srid(point, *_THREE_DIMENSIONAL)),
                true=exp.and_(flat, between(4)),
            ),
            exp.If(this=exp.and_(*(s.copy() for s in one_system)), true=flat.copy()),
        ]
    )


def point_property(value: exp.Expression, name: str) -> exp.Expression:
    """A point's own part: a coordinate, its srid, or its crs."""
    if name in _COORDINATES:
        return _at(value, _COORDINATES[name])
    srid = exp.Cast(this=_at(value, 1), to=exp.DataType.build("BIGINT"))
    if name == "srid":
        return srid
    if name == "crs":
        return exp.Case(
            this=srid,
            ifs=[
                exp.If(this=exp.Literal.number(code), true=exp.Literal.string(crs))
                for code, crs in _CRS.items()
            ],
        )
    raise CypherTranslateError(f"A point has no property {name!r}")


def returned(value: list) -> Point:
    """The engine's list for a point, as the point."""
    srid, *coordinates = value
    return Point(int(srid), tuple(float(c) for c in coordinates))


def bindable(value: Point) -> list[float]:
    """A client's point as the engine is handed it."""
    return [float(value.srid), *value.coordinates]
