# Copyright (c) 2026 Kenneth Stott
# Canary: ad626916-a2d8-4c3f-8c7e-407ef5b3edb2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The nested reads Provisa is compared on with Hasura, PostGraphile and Apollo Server with Prisma
(REQ-2396, amended 2026-12-13: repeated queries with changing variables in different shapes; amended
2026-12-15: every form against each, Apollo Server with Prisma among them), over the NYC TLC tables.

A form is written once, as a tree of reads (``Read``), and spelled for each product from it
(``spell``): with its values as GraphQL variables, or written in the query's text. An answer is
brought back to one shape from the same tree (``answer_of``), so two products' answers are compared
whole: every parent, every child under its own parent, and the order of every list that asked for
one.

The eight forms, by the number the requirement's brief gives them (``KINDS``):

1. ``zone_trips``: one zone by its id with its first N trips in order;
2. ``zone_trips_unordered``: one zone with all its trips, no order asked for;
3. ``zones_few``: every zone with a few trips each; ``zones_page``: a page of 20 zones, the same;
4. ``trip_zone``: N trips, each with its zone (child to parent);
5. ``two_lists``: one zone with two child lists, the trips that began there and those that ended;
6. ``three_levels``: one zone, its first N trips, and the zone each ended in;
7. ``child_filter``: one zone with its first N trips between two dates; ``parent_filter``: the
   zones with a trip between two ids (the parent filtered through its children);
8. ``zone_aggregate``: one zone with the count and the total of its trips. Provisa serves no
   aggregate under a parent row (``NOT_EXPRESSIBLE``), so its text asks for the same values with a
   second root field.

``draw`` takes a request's values from the keys in the data (``Keys``), by a generator the caller
seeds: zones weighted by their trips, trip ids, dates, limits from a small set. Nothing about a
product enters a draw, so every product is sent the same values in the same order.

PostGraphile answers a list as a connection (``nodes``), filters with the connection-filter plugin
(``filter``, its operators named in words) and orders by an enum of each column
(``competitors/postgraphile``). Its relationships are the smart tags of
``postgraphile.tags.json5``, named by its default inflection.

Apollo Server with Prisma (``competitors/apollo``) has the schema its resolvers were written with
(``schema.graphql``): Hasura's arguments (``where``, ``order_by``, ``limit``) and names, the
conditions in Prisma's own filter names (``equals``, ``gte``, a relation's ``some``), which its
resolvers hand to Prisma, and the aggregate of a zone's trips as a field of the zone.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import random
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cache, cached_property
from itertools import accumulate
from typing import Any

import competitor_check as cc
import competitor_volume as cv
import configurations as cf
import tlc

# The products Provisa is compared with on the nested forms. A run names one or more of them.
COMPETITORS = ("hasura", "postgraphile", "apollo")
PRODUCTS = ("provisa", *COMPETITORS)
TRIP_COLUMNS = cv.TRIP_FORM_COLUMNS
ZONE_COLUMNS = cv.ZONE_FORM_COLUMNS
DROPOFF_ZONE = "dropoff_zone_id"
PICKED_UP_AT = "pickup_datetime"

# What each product calls a root field and a relationship. Provisa's are given to the relationships
# of its config (``add_relationships``), Hasura's to its metadata (``add_hasura_relationships``),
# PostGraphile's are its default inflection of the smart tags' foreign keys, Apollo's the fields of
# its schema.graphql and the relations relate.mjs adds to its Prisma schema.
NAMES: dict[str, dict[str, str]] = {
    "provisa": {
        "zones": "pb__taxiZones",
        "trips": "pb__taxiTrips",
        "trips_aggregate": "pb__taxiTripsAggregate",
        "pickups": "taxiTrips",
        "dropoffs": "dropoffTrips",
        "pickup_zone": "pickupZone",
        "dropoff_zone": "dropoffZone",
        "parents": "pb__benchParents",
        "children": "children",
    },
    "hasura": {
        "zones": "taxi_zones",
        "trips": "taxi_trips",
        "pickups": "taxi_trips",
        "pickups_aggregate": "taxi_trips_aggregate",
        "dropoffs": "dropoff_trips",
        "pickup_zone": "pickup_zone",
        "dropoff_zone": "dropoff_zone",
        "parents": "bench_parents",
        "children": "children",
    },
    "postgraphile": {
        "zones": "allTaxiZones",
        "trips": "allTaxiTrips",
        "pickups": "taxiTripsByPickupZoneId",
        "dropoffs": "taxiTripsByDropoffZoneId",
        "pickup_zone": "taxiZoneByPickupZoneId",
        "dropoff_zone": "taxiZoneByDropoffZoneId",
        "parents": "allBenchParents",
        "children": "benchChildrenByOfParent",
    },
    "apollo": {
        "zones": "taxi_zones",
        "trips": "taxi_trips",
        "pickups": "taxi_trips",
        "pickups_aggregate": "taxi_trips_aggregate",
        "dropoffs": "dropoff_trips",
        "pickup_zone": "pickup_zone",
        "dropoff_zone": "dropoff_zone",
        "parents": "bench_parents",
        "children": "children",
    },
}
TYPES = {
    "provisa": {"int": "Int", "timestamp": "DateTime"},
    "hasura": {"int": "Int", "timestamp": "timestamp"},
    "postgraphile": {"int": "Int", "timestamp": "Datetime"},
    "apollo": {"int": "Int", "timestamp": "Timestamp"},
}
# PostGraphile's connection-filter operators, by the name the forms give each.
FILTER_OPERATORS = {
    "eq": "equalTo",
    "gt": "greaterThan",
    "gte": "greaterThanOrEqualTo",
    "lt": "lessThan",
}
# Prisma's filter operators, which Apollo's resolvers hand to it as they are.
PRISMA_OPERATORS = {"eq": "equals", "gt": "gt", "gte": "gte", "lt": "lt"}
# The products whose names are the tables' and columns' own, and whose filter through a
# relationship names any of its rows (``some``).
SNAKE = ("hasura", "apollo")
SOME = ("postgraphile", "apollo")

NOT_EXPRESSIBLE: dict[tuple[str, str], str] = {
    ("provisa", "zone_aggregate"): (
        "no aggregate field under a parent row: the same count and total are asked for with a "
        "second root field over the trips of that zone, in the one request"
    ),
}

# Further shapes of form 8 that one product cannot answer in one request of any spelling, so no
# row of any table holds them.
NOT_COMPARED = {
    "an aggregate of each of many parents' children, beside the parents": (
        "Provisa: no aggregate field under a parent row, and a second root field answers one "
        "parent. Hasura: expressible"
    ),
}


# --------------------------------------------------------------------------------------------
# A read, and how each product spells it
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Var:
    name: str
    type: str = "int"


@dataclass(frozen=True)
class Where:
    """A condition on a column of the read's rows, or of the rows ``through`` a relationship."""

    column: str
    op: str
    value: Var
    through: str | None = None


@dataclass(frozen=True)
class Read:
    """One level: the rows of ``name`` (a root field or a relationship), their columns, and the
    levels under them. ``many`` is False where the relationship reaches one row."""

    name: str
    columns: tuple[str, ...]
    where: tuple[Where, ...] = ()
    order: tuple[str, ...] = ()
    limit: Var | int | None = None
    under: tuple[Read, ...] = ()
    many: bool = True
    # The count of the trips of this level's zone and the total of this column of them.
    total_of: str | None = None

    def selecting(self, columns: Callable[[tuple[str, ...]], tuple[str, ...]]) -> Read:
        return Read(
            self.name,
            columns(self.columns),
            self.where,
            self.order,
            self.limit,
            tuple(u.selecting(columns) for u in self.under),
            self.many,
            self.total_of,
        )


def _styled(product: str, name: str) -> str:
    return name if product in SNAKE else cv.camel(name)


def _literal(value: Any) -> str:
    return json.dumps(value)


class _Speller:
    """The text of one read for one product; ``values`` None leaves each value a variable."""

    def __init__(self, product: str, values: Mapping[str, Any] | None) -> None:
        self.product, self.values = product, values
        self.used: dict[str, Var] = {}

    def value(self, v: Var | int) -> str:
        if isinstance(v, int):
            return str(v)
        self.used[v.name] = v
        return f"${v.name}" if self.values is None else _literal(self.values[v.name])

    def operator(self, op: str) -> str:
        if self.product == "postgraphile":
            return FILTER_OPERATORS[op]
        if self.product == "apollo":
            return PRISMA_OPERATORS[op]
        return op if self.product == "provisa" else f"_{op}"

    def conditions(self, where: Iterable[Where]) -> str:
        """``{column: {op: value, op: value}}``, the conditions of one column together. Rows
        ``through`` a relationship are any of its rows on PostGraphile and Apollo (``some``), as
        they are on the others without saying so."""
        own: dict[str, list[str]] = {}
        through: dict[str, list[Where]] = {}
        for w in where:
            if w.through is not None:
                through.setdefault(w.through, []).append(Where(w.column, w.op, w.value))
                continue
            own.setdefault(_styled(self.product, w.column), []).append(
                f"{self.operator(w.op)}: {self.value(w.value)}"
            )
        parts = [f"{column}: {{{', '.join(ops)}}}" for column, ops in own.items()]
        for name, conditions in through.items():
            inner = self.conditions(conditions)
            inner = f"{{some: {inner}}}" if self.product in SOME else inner
            parts.append(f"{NAMES[self.product][name]}: {inner}")
        return "{" + ", ".join(parts) + "}"

    def arguments(self, r: Read) -> list[str]:
        if self.product == "postgraphile":
            return self.connection_arguments(r)
        args = []
        if r.where:
            args.append(f"where: {self.conditions(r.where)}")
        if r.order:
            by = [f"{{{_styled(self.product, c)}: asc}}" for c in r.order]
            args.append(f"order_by: {by[0] if len(by) == 1 else '[' + ', '.join(by) + ']'}")
        if r.limit is not None:
            args.append(f"limit: {self.value(r.limit)}")
        return args

    def connection_arguments(self, r: Read) -> list[str]:
        """PostGraphile's: ``filter``, ``orderBy`` (each column's ``_ASC``) and ``first``."""
        args = []
        if r.where:
            args.append(f"filter: {self.conditions(r.where)}")
        if r.order:
            args.append(f"orderBy: [{', '.join(f'{c.upper()}_ASC' for c in r.order)}]")
        if r.limit is not None:
            args.append(f"first: {self.value(r.limit)}")
        return args

    def read(self, r: Read) -> str:
        args = self.arguments(r)
        fields = [_styled(self.product, c) for c in r.columns] + [self.read(u) for u in r.under]
        if r.total_of is not None and self.product == "hasura":
            name = NAMES["hasura"]["pickups_aggregate"]
            fields.append(f"{name} {{ {self.aggregate(r.total_of)} }}")
        if r.total_of is not None and self.product == "postgraphile":
            name = NAMES["postgraphile"]["pickups"]
            column = _styled(self.product, r.total_of)
            fields.append(f"{name} {{ totalCount aggregates {{ sum {{ {column} }} }} }}")
        if r.total_of is not None and self.product == "apollo":
            name = NAMES["apollo"]["pickups_aggregate"]
            column = _styled(self.product, r.total_of)
            fields.append(f"{name} {{ count sum {{ {column} }} }}")
        named = NAMES[self.product][r.name] + (f"({', '.join(args)})" if args else "")
        selected = " ".join(fields)
        if self.product == "postgraphile" and r.many:
            return f"{named} {{ nodes {{ {selected} }} }}"
        return f"{named} {{ {selected} }}"

    def aggregate(self, column: str) -> str:
        return f"aggregate {{ count sum {{ {_styled(self.product, column)} }} }}"

    def document(self, r: Read) -> str:
        roots = [self.read(r)]
        if r.total_of is not None and self.product == "provisa":
            (key,) = r.where
            of_zone = self.conditions([Where(tlc.TRIP_ZONE, key.op, key.value)])
            name = NAMES["provisa"]["trips_aggregate"]
            roots.append(f"{name}(where: {of_zone}) {{ {self.aggregate(r.total_of)} }}")
        body = "{ " + " ".join(roots) + " }"
        if self.values is not None:
            return f"query {body}"
        types = TYPES[self.product]
        declared = ", ".join(f"${v.name}: {types[v.type]}!" for v in self.used.values())
        return f"query({declared}) {body}"


# --------------------------------------------------------------------------------------------
# An answer, in one shape for every product
# --------------------------------------------------------------------------------------------


def _level(product: str, r: Read, held: Any, beside: Any) -> Any:
    """``held`` (the rows of ``r`` as the product sent them) as tuples: the row's columns, its
    total when it has one, then each level under it. A list with no order is sorted."""
    if not r.many:
        return None if held is None else _row(product, r, held, beside)
    listed = held["nodes"] if product == "postgraphile" else held
    rows = [_row(product, r, row, beside) for row in listed]
    return rows if r.order else sorted(rows, key=repr)


def _total(product: str, r: Read, row: Mapping[str, Any], beside: Any) -> list[Any]:
    """The count and the total of the row's trips, as the product sent them."""
    column = _styled(product, r.total_of or "")
    if product == "postgraphile":
        connection = row[NAMES["postgraphile"]["pickups"]]
        return [connection["totalCount"], cc.norm(connection["aggregates"]["sum"][column])]
    if product == "apollo":
        held = row[NAMES["apollo"]["pickups_aggregate"]]
        return [held["count"], cc.norm(held["sum"][column])]
    total = beside if product == "provisa" else row[NAMES["hasura"]["pickups_aggregate"]]
    figures = total["aggregate"]
    return [figures["count"], cc.norm(figures["sum"][column])]


def _row(product: str, r: Read, row: Mapping[str, Any], beside: Any) -> tuple[Any, ...]:
    out = [cc.norm(row[_styled(product, c)]) for c in r.columns]
    if r.total_of is not None:
        out += _total(product, r, row, beside)
    return (*out, *(_level(product, u, row[NAMES[product][u.name]], None) for u in r.under))


def answer_of(product: str, r: Read, data: Mapping[str, Any]) -> list[Any]:
    beside = data[NAMES["provisa"]["trips_aggregate"]] if _two_roots(product, r) else None
    return _level(product, r, data[NAMES[product][r.name]], beside)


def _two_roots(product: str, r: Read) -> bool:
    return product == "provisa" and r.total_of is not None


def values_in(r: Read, answer: Any, column: str) -> list[Any]:
    """Every value of ``column`` in an answer, at any level that selects it."""
    if answer is None:
        return []
    out = []
    for row in answer if r.many else [answer]:
        if column in r.columns:
            out.append(row[r.columns.index(column)])
        deeper = len(row) - len(r.under)
        for u, held in zip(r.under, row[deeper:], strict=True):
            out += values_in(u, held, column)
    return out


# --------------------------------------------------------------------------------------------
# The keys in the data
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ZoneKey:
    """A zone's id and how many trips the role reads that began in it, and ended in it."""

    id: int
    pickups: int
    dropoffs: int


@dataclass(frozen=True)
class Keys:
    """What requests draw their values from: the zones, the highest trip id, and the days."""

    zones: tuple[ZoneKey, ...]
    last_trip: int
    first_day: datetime
    days: int
    # the ordered forms (``ORDERED``) are drawn for parents with few rows (``alone``)
    sparse: bool = False

    def weighted(self, eligible: Callable[[ZoneKey], bool]) -> _Weighted:
        return _Weighted(tuple(z for z in self.zones if eligible(z)))


@dataclass(frozen=True)
class _Weighted:
    """Zones drawn as often as they have trips."""

    zones: tuple[ZoneKey, ...]

    def __post_init__(self) -> None:
        if not self.zones:
            raise ValueError("no zone has the trips this form and size need")

    @cached_property
    def _upto(self) -> list[int]:
        return list(accumulate(z.pickups for z in self.zones))

    def draw(self, rng: random.Random) -> int:
        at = bisect_left(self._upto, rng.randint(1, self._upto[-1]))
        return self.zones[at].id


def read_keys(rows: Callable[[str], list[dict[str, Any]]], restricted: bool) -> Keys:
    """The keys as the role reads them (``rows`` runs a statement): the restricted role's counts
    are of the trips its row filter leaves."""
    mine = f"{cf.FILTER_COLUMN} = {cf.FILTER_VALUE}" if restricted else "TRUE"

    def counts(column: str) -> dict[int, int]:
        sql = f"SELECT {column} AS id, count(*) AS n FROM {tlc.TRIPS_TABLE} WHERE {mine} GROUP BY 1"
        return {r["id"]: r["n"] for r in rows(sql)}

    pickups, dropoffs = counts(tlc.TRIP_ZONE), counts(DROPOFF_ZONE)
    ids = [r["id"] for r in rows(f"SELECT {tlc.ZONE_KEY} AS id FROM {tlc.ZONES_TABLE} ORDER BY 1")]
    (span,) = rows(
        f"SELECT max({tlc.TRIP_KEY}) AS last, percentile_disc(0.001) WITHIN GROUP "
        f"(ORDER BY {PICKED_UP_AT}) AS first, percentile_disc(0.999) WITHIN GROUP "
        f"(ORDER BY {PICKED_UP_AT}) AS until FROM {tlc.TRIPS_TABLE}"
    )
    first = datetime.combine(span["first"].date(), datetime.min.time())
    return Keys(
        tuple(ZoneKey(i, pickups.get(i, 0), dropoffs.get(i, 0)) for i in ids),
        span["last"],
        first,
        (span["until"] - first).days + 1,
    )


# --------------------------------------------------------------------------------------------
# The forms
# --------------------------------------------------------------------------------------------

Values = dict[str, Any]
Draw = Callable[[random.Random, Keys, int, bool], Values]

ZONE, N, AFTER, FIRST, LAST = Var("zone"), Var("n"), Var("after"), Var("first"), Var("last")
SINCE, UNTIL = Var("since", "timestamp"), Var("until", "timestamp")
BY_ZONE = (Where(tlc.ZONE_KEY, "eq", ZONE),)
SIZES = (1, 100, 1_000, 10_000)
# The children each of many parents is asked for.
FEW = (8, 10, 12)
PAGE = 20
# A limit of the mix is one of these shares of its size.
LIMIT_SHARES = (0.8, 1.0, 1.2)
# How many days a filter on the child spans, by size.
DAYS = {1: 1, 100: 2, 1_000: 7, 10_000: 14}


def limit_of(rng: random.Random, size: int, varied: bool) -> int:
    """The size itself, or in the mix one of a small set around it."""
    return max(1, round(size * rng.choice(LIMIT_SHARES))) if varied and size > 1 else size


def _about(size: int) -> Callable[[ZoneKey], bool]:
    return lambda z: max(1, size // 2) <= z.pickups <= 2 * size


@cache
def _zones(keys: Keys, kind: str, size: int) -> _Weighted:
    need = int(size * max(LIMIT_SHARES))
    rules: dict[str, Callable[[ZoneKey], bool]] = {
        "holding": lambda z: z.pickups >= need,
        "about": _about(size),
        "both": lambda z: min(z.pickups, z.dropoffs) >= need,
        "dense": lambda z: z.pickups >= need * 2 * keys.days / DAYS.get(size, keys.days),
    }
    return keys.weighted(rules[kind])


def _draw_zone(kind: str, limited: bool) -> Draw:
    def draw(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
        zone = {"zone": _zones(keys, kind, size).draw(rng)}
        return zone | ({"n": limit_of(rng, size, varied)} if limited else {})

    return draw


def _draw_two(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    each = max(1, size // 2)
    return {"zone": _zones(keys, "both", each).draw(rng), "n": limit_of(rng, each, varied)}


def _draw_few(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    return {"n": rng.choice(FEW)}


def _draw_page(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    return {"after": rng.randrange(0, len(keys.zones) - PAGE + 1), "n": rng.choice(FEW)}


def _draw_trips(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    n = limit_of(rng, size, varied)
    # A filtered role reads past the trips it may not see: start far enough from the last one.
    return {"first": rng.randint(1, keys.last_trip - 10 * n - 100), "n": n}


def _draw_dates(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    since = keys.first_day + timedelta(days=rng.randint(0, keys.days - DAYS[size]))
    until = since + timedelta(days=DAYS[size])
    zone = _zones(keys, "dense", size).draw(rng)
    dates = {"since": since.isoformat(), "until": until.isoformat()}
    return {"zone": zone, "n": limit_of(rng, size, varied)} | dates


def _draw_span(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    wide = 1 if size == 1 else size * 10
    first = rng.randint(1, keys.last_trip - wide)
    return {"first": first, "last": first + wide}


@dataclass(frozen=True)
class Kind:
    """One of the forms: the number it has in the brief, its tree, the sizes it is asked at (the
    rows of the answer, about), how its values are drawn, and the column each row of its answer
    holds once."""

    number: int
    said: str
    read: Read
    sizes: tuple[int, ...]
    draw: Draw
    counted: str = tlc.TRIP_KEY


# The children of many parents are ordered as an index of theirs is: in the order of their ids,
# PostgreSQL reads the whole table once a parent (seconds a request on both products).
BY_ID, BY_ZONE_ID, BY_TIME = (tlc.TRIP_KEY,), (tlc.ZONE_KEY,), (PICKED_UP_AT, tlc.TRIP_KEY)


def _trips(name: str = "pickups", **more: Any) -> Read:
    return Read(name, TRIP_COLUMNS, **{"order": BY_ID, "limit": N, **more})


def _one_zone(*under: Read, **more: Any) -> Read:
    return Read("zones", ZONE_COLUMNS, BY_ZONE, under=under, **more)


_HAS_TRIP = tuple(
    Where(tlc.TRIP_KEY, op, at, through="pickups") for op, at in (("gte", FIRST), ("lt", LAST))
)
_BETWEEN = (Where(PICKED_UP_AT, "gte", SINCE), Where(PICKED_UP_AT, "lt", UNTIL))

KINDS: dict[str, Kind] = {
    "zone_trips": Kind(
        1,
        "one zone with its first N trips, in order",
        _one_zone(_trips()),
        SIZES,
        _draw_zone("holding", limited=True),
    ),
    "zone_trips_unordered": Kind(
        2,
        "one zone with all its trips, no order asked for",
        _one_zone(_trips(order=(), limit=None)),
        SIZES,
        _draw_zone("about", limited=False),
    ),
    "zones_few": Kind(
        3,
        "every zone with its first 8 to 12 trips by time",
        Read("zones", ZONE_COLUMNS, order=BY_ZONE_ID, under=(_trips(order=BY_TIME),)),
        (2_500,),
        _draw_few,
    ),
    "zones_page": Kind(
        3,
        "a page of 20 zones, each with its first 8 to 12 trips by time",
        Read(
            "zones",
            ZONE_COLUMNS,
            (Where(tlc.ZONE_KEY, "gt", AFTER),),
            BY_ZONE_ID,
            PAGE,
            (_trips(order=BY_TIME),),
        ),
        (200,),
        _draw_page,
    ),
    "trip_zone": Kind(
        4,
        "N trips, each with its zone",
        _trips(
            "trips",
            where=(Where(tlc.TRIP_KEY, "gte", FIRST),),
            under=(Read("pickup_zone", ZONE_COLUMNS, many=False),),
        ),
        SIZES,
        _draw_trips,
    ),
    "two_lists": Kind(
        5,
        "one zone with its first N/2 trips begun there and its first N/2 ended there",
        _one_zone(_trips(), _trips("dropoffs")),
        (2, 100, 1_000, 10_000),
        _draw_two,
    ),
    "three_levels": Kind(
        6,
        "one zone, its first N trips, and the zone each ended in",
        _one_zone(_trips(under=(Read("dropoff_zone", ZONE_COLUMNS, many=False),))),
        SIZES,
        _draw_zone("holding", limited=True),
    ),
    "child_filter": Kind(
        7,
        "one zone with its first N trips between two dates",
        _one_zone(_trips(where=_BETWEEN)),
        SIZES,
        _draw_dates,
    ),
    "parent_filter": Kind(
        7,
        "the zones with a trip between two trip ids",
        Read("zones", ZONE_COLUMNS, _HAS_TRIP, BY_ZONE_ID),
        (1, 100),
        _draw_span,
        counted=tlc.ZONE_KEY,
    ),
    "zone_aggregate": Kind(
        8,
        "one zone with the count and total of its N trips",
        _one_zone(total_of="total_amount"),
        SIZES,
        _draw_zone("about", limited=False),
        counted=tlc.ZONE_KEY,
    ),
}
# Many parents (REQ-2404, the form of a nested read follows the indexes): PARENTS rows with CHILDREN
# children each (nested_index.wide_sql), and the share of them a request reads, by an indexed column
# of theirs: one, twenty, one in a hundred, all. The size of a cell is its parents.
PARENTS_TABLE, CHILDREN_TABLE = "bench_parents", "bench_children"
PARENT_KEY, PARENT_RANK, CHILD_KEY, CHILD_PARENT = "parent_id", "rank", "child_id", "of_parent"
PARENTS, CHILDREN = 200_000, 3


def _draw_ranks(rng: random.Random, keys: Keys, size: int, varied: bool) -> Values:
    first = rng.randint(1, PARENTS - size + 1)
    return {"first": first, "last": first + size}


WIDE: dict[str, Kind] = {
    "parents_children": Kind(
        9,
        f"N of {PARENTS:,} parents by an indexed column, each with its {CHILDREN} children",
        Read(
            "parents",
            (PARENT_KEY, PARENT_RANK, "name"),
            (Where(PARENT_RANK, "gte", FIRST), Where(PARENT_RANK, "lt", LAST)),
            (PARENT_KEY,),
            under=(Read("children", (CHILD_KEY, "amount", "label"), order=(CHILD_KEY,)),),
        ),
        (1, 20, PARENTS // 100, PARENTS),
        _draw_ranks,
        counted=CHILD_KEY,
    ),
}
# Every form a cell may name. The mix and the tables of every form are of KINDS alone.
FORMS = KINDS | WIDE


def leaving_out(kinds: Mapping[str, Kind], column: str) -> dict[str, Kind]:
    """Every form of ``kinds`` with ``column`` selected at none of its levels."""

    def kept(columns: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(c for c in columns if c != column)

    return {name: replace(kind, read=kind.read.selecting(kept)) for name, kind in kinds.items()}


# The flat and nested reads of the 2026-12-13 run, as that run sent them (its slower cases are
# measured again beside these): no value changes but the zone's, which is the busiest one.
CARRIED: dict[str, Kind] = {
    "trips": Kind(0, "the first N trips, flat", _trips("trips"), cv.SIZES, _draw_few),
    "zone_trips": KINDS["zone_trips"],
}


@dataclass(frozen=True, order=True)
class Cell:
    """A form at a size."""

    kind: str
    size: int

    @property
    def key(self) -> str:
        return f"{self.kind}_{self.size}"


def cells(kinds: Iterable[str] = KINDS, largest: int | None = None) -> list[Cell]:
    """Every form at every size it has, none above ``largest``."""
    return [Cell(k, n) for k in kinds for n in FORMS[k].sizes if largest is None or n <= largest]


# The forms that read a parent's first rows in order, with the rows the parent has of each list.
ORDERED: dict[str, Callable[[ZoneKey], tuple[int, ...]]] = {
    "zone_trips": lambda z: (z.pickups,),
    "two_lists": lambda z: (z.pickups, z.dropoffs),
}


def lists_of(kind: str) -> int:
    """How many lists an ordered form reads under its parent: its size is the rows of them all."""
    return len(ORDERED[kind](ZoneKey(0, 0, 0)))


def cells_at(kinds: Iterable[str], limits: Iterable[int]) -> list[Cell]:
    """Each ordered form of ``kinds`` with each of ``limits`` as the limit of every list."""
    held = list(limits)
    return [Cell(k, n * lists_of(k)) for k in kinds for n in held]


@dataclass(frozen=True)
class Asked:
    """One request of a sequence: its cell and its values."""

    cell: Cell
    values: Values = field(hash=False)


def spelled(product: str, kind: Kind, values: Values, in_text: bool, cached: bool = False) -> dict:
    """The request's GraphQL document and variables, as ``product`` is sent them."""
    speller = _Speller(product, values if in_text else None)
    query = speller.document(kind.read)
    if cached:
        query = cv.cached_text(query)
    given = {} if in_text else {name: values[name] for name in speller.used}
    return {"query": query, "variables": given}


def marker(product: str, kind: Kind) -> bytes:
    """What stands once in an answer for each of its rows: the key alone, as PostgreSQL's JSON
    functions do not agree on a space before the colon."""
    return f'"{_styled(product, kind.counted)}"'.encode()


# --------------------------------------------------------------------------------------------
# The sequences
# --------------------------------------------------------------------------------------------

SEED = 2396
# The sizes of the mix: 1 in n^2, so that one request in 25 asks for 10,000 rows.
SIZE_EXPONENT = 2.0


def alone(cell: Cell, keys: Keys, stream: str, length: int, seed: int = SEED) -> list[Asked]:
    """``length`` requests of one cell: the size stands still, every other value is drawn. With
    ``keys.sparse`` an ordered form's zones are those with few rows (``sparse_zones``), every one
    as likely as another: drawn by their trips, the least sparse would come first. No other form
    has such a draw, and nested_bench.py refuses to compare one: what still comes here is the
    warm-up that proves the cores, which is the same in both draws."""
    rng = random.Random(f"{seed}/{cell.key}/{stream}")
    if keys.sparse and cell.kind in ORDERED:
        zones, n = sparse_zones(cell, keys), limit_in(cell)
        return [Asked(cell, {"zone": rng.choice(zones).id, "n": n}) for _ in range(length)]
    kind = FORMS[cell.kind]
    return [Asked(cell, kind.draw(rng, keys, cell.size, False)) for _ in range(length)]


def limit_in(cell: Cell) -> int:
    """The limit of each list of an ordered form's cell."""
    return max(1, cell.size // lists_of(cell.kind))


def sparse_zones(cell: Cell, keys: Keys) -> list[ZoneKey]:
    """The zones with few rows for an ordered form's cell: fewer trips than the limit in every
    list it reads, and at least one in each, but at a limit of 1, where fewer is none."""
    if cell.kind not in ORDERED:
        raise ValueError(f"a sparse zone is of {', '.join(ORDERED)}, not {cell.kind}")
    n, rows = limit_in(cell), ORDERED[cell.kind]
    zones = [z for z in keys.zones if max(rows(z)) < n and (n == 1 or min(rows(z)) > 0)]
    if not zones:
        raise ValueError(f"no zone has fewer than {n} trips in every list of {cell.kind}")
    return zones


def size_weights(sizes: Sequence[int]) -> list[float]:
    return [1 / (rank**SIZE_EXPONENT) for rank, _ in enumerate(sorted(sizes), start=1)]


def mixed(
    keys: Keys,
    stream: str,
    length: int,
    seed: int = SEED,
    largest: int | None = None,
    without: Collection[str] = (),
) -> list[Asked]:
    """The warm mix: the eight forms as often as each other (a form of two reads in either), each
    at a size drawn with small ones first, limits varied too. ``without`` names the cells left
    out for both products: those one of them fails to answer."""
    rng = random.Random(f"{seed}/mix/{stream}")
    by_number: dict[int, list[str]] = {}
    for name, kind in KINDS.items():
        by_number.setdefault(kind.number, []).append(name)
    numbers = sorted(by_number)
    sizes = {
        name: [
            n
            for n in kind.sizes
            if (largest is None or n <= largest) and Cell(name, n).key not in without
        ]
        for name, kind in KINDS.items()
    }
    out = []
    for _ in range(length):
        names = [n for n in by_number[rng.choice(numbers)] if sizes[n]]
        if not names:
            continue
        name = rng.choice(names)
        size = rng.choices(sizes[name], size_weights(sizes[name]))[0]
        out.append(Asked(Cell(name, size), KINDS[name].draw(rng, keys, size, True)))
    return out


# --------------------------------------------------------------------------------------------
# The products' models
# --------------------------------------------------------------------------------------------


def add_relationships(config: dict[str, Any]) -> None:
    """Provisa's config with the relationships the forms walk, beside the one it has (a zone's
    trips, begun there)."""

    def relationship(
        name: str, kind: str, source: tuple[str, str], target: tuple[str, str]
    ) -> dict[str, Any]:
        return {
            "id": f"bench-{name.replace('_', '-')}",
            "alias": name.upper(),
            "graphql_alias": NAMES["provisa"][name],
            "cardinality": kind,
            "relation_kind": "related",
            "source_table_id": source[0],
            "source_column": source[1],
            "target_table_id": target[0],
            "target_column": target[1],
        }

    zone = (tlc.ZONES_TABLE, tlc.ZONE_KEY)
    began, ended = (tlc.TRIPS_TABLE, tlc.TRIP_ZONE), (tlc.TRIPS_TABLE, DROPOFF_ZONE)
    config["relationships"] += [
        relationship("dropoffs", "one-to-many", zone, ended),
        relationship("pickup_zone", "many-to-one", began, zone),
        relationship("dropoff_zone", "many-to-one", ended, zone),
    ]


# Hasura answers null for a column of a row only through an inherited role: one role of it reads
# every other column of the rows the filter leaves, the other the masked column of no row.
HASURA_ROWS_ROLE, HASURA_MASK_ROLE = f"{cf.RESTRICTED_ROLE}_rows", f"{cf.RESTRICTED_ROLE}_mask"


def add_hasura_relationships(metadata: dict[str, Any], governed: bool) -> None:
    """Hasura's metadata with the same relationships and, when governed, the restricted role: the
    same row filter as Provisa's, and the masked column null."""
    tables = {t["table"]["name"]: t for t in metadata["sources"][0]["tables"]}
    zones, trips = tables[tlc.ZONES_TABLE], tables[tlc.TRIPS_TABLE]

    def manual(name: str, remote: str, mine: str, theirs: str) -> dict[str, Any]:
        mapped = {
            "remote_table": {"schema": "public", "name": remote},
            "column_mapping": {mine: theirs},
        }
        return {"name": NAMES["hasura"][name], "using": {"manual_configuration": mapped}}

    zones["array_relationships"].append(
        manual("dropoffs", tlc.TRIPS_TABLE, tlc.ZONE_KEY, DROPOFF_ZONE)
    )
    trips["object_relationships"].append(
        manual("dropoff_zone", tlc.ZONES_TABLE, DROPOFF_ZONE, tlc.ZONE_KEY)
    )
    if not governed:
        return
    read = [c.name for c in tlc.TRIP_COLUMNS if c.name != cf.MASKED_COLUMN]
    kept = {cf.FILTER_COLUMN: {"_eq": cf.FILTER_VALUE}}

    def permission(role: str, columns: list[str], rows: dict[str, Any]) -> dict[str, Any]:
        granted = {"columns": columns, "filter": rows, "allow_aggregations": True}
        return {"role": role, "permission": granted}

    trips["select_permissions"] = [
        permission(HASURA_ROWS_ROLE, read, kept),
        # Every column, not the masked one alone: Hasura reads a column that only one of the two
        # roles has through a CASE on that role's filter, and then no index serves its order or
        # its join. Granted to both, the others are read plain and the masked one is the only CASE.
        permission(HASURA_MASK_ROLE, [*read, cf.MASKED_COLUMN], {tlc.TRIP_KEY: {"_lt": 0}}),
    ]
    zones["select_permissions"] = [
        permission(role, [c.name for c in tlc.ZONE_COLUMNS], {})
        for role in (HASURA_ROWS_ROLE, HASURA_MASK_ROLE)
    ]
    metadata["inherited_roles"] = [
        {"role_name": cf.RESTRICTED_ROLE, "role_set": [HASURA_ROWS_ROLE, HASURA_MASK_ROLE]}
    ]
