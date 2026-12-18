# Copyright (c) 2026 Kenneth Stott
# Canary: 6493018c-17b6-475d-adbd-a0893eb434d0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor comparison's correctness gate (REQ-2396): every GraphQL query form, written in
each product's own syntax, returns the same rows from Provisa's GraphQL front door, Hasura v2
Community Edition, PostGraphile v5 and, as a hand-written-resolver baseline reported apart from
the three that generate their API, Apollo Server 5 with resolvers over Prisma, all reading the one
bench PostgreSQL database.

Each product serves ``taxi_zones`` and ``taxi_trips`` (the NYC TLC records, tlc.py; nothing is
generated) and their one relationship (each zone's trips) under its own default naming:

* Provisa: the perf demo's config cut to its one PostgreSQL source with the TLC tables
  (``competitor_volume.provisa_tlc_config``): ``pb__taxiTrips``, ``taxiTrips``.
* Hasura: tables tracked by ``competitors/hasura/metadata_tlc.json`` (``taxi_trips``,
  ``taxi_trips_by_pk``, ``taxi_trips_aggregate``; relationship ``taxi_trips``).
* PostGraphile: the Amber preset plus @graphile/pg-aggregates (``allTaxiTrips``,
  ``taxiTripByTripId``, ``taxiTripsByPickupZoneId``), its relationship from the smart tag in
  ``competitors/postgraphile/postgraphile.tags.json5``.
* Constellation, Nhost's engine: the same metadata as Hasura's (``competitors/constellation``) and
  Hasura's API, so it is sent Hasura's text for every form.
* Apollo Server + Prisma (``competitors/apollo``): the Prisma models ``prisma db pull`` reads from
  the database (``taxi_zones``, ``taxi_trips``), served by hand-written resolvers under the
  models' names (``taxi_trips``, ``taxi_trips_by_pk``, ``taxi_trips_aggregate``; relation
  ``taxi_trips``, which ``relate.mjs`` adds to the introspected schema), a list's ``where`` in
  Prisma's own filters (``{equals: ...}``, ``competitors/apollo/schema.graphql``).

A form's answer is reduced to rows of the form's columns (a nested answer to one row per child,
its parent's columns beside the child's) with every value normalised (``norm``), and the
row multisets must be equal and not empty. No timing: a form is timed only once it passes here.

Usage, against a running stack (``docker compose --profile competitors up -d`` and a Provisa
server on the config ``provisa_tlc_config`` writes, the TLC files loaded by tlc.py)::

    python competitor_check.py --provisa http://127.0.0.1:8001 \\
        --hasura http://127.0.0.1:28181 --postgraphile http://127.0.0.1:25678 \\
        --apollo http://127.0.0.1:24000 --constellation http://127.0.0.1:28000 --zone 132
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
PERF = HERE.parent
COMPETITORS = HERE / "competitors"
HASURA_METADATA = COMPETITORS / "hasura" / "metadata_tlc.json"

# The products that generate their GraphQL API from the database, and the hand-written-resolver
# baseline reported apart from them (REQ-2396).
GENERATED = ("provisa", "hasura", "postgraphile", "constellation")
BASELINES = ("apollo",)
PRODUCTS = GENERATED + BASELINES
LABEL = {
    "provisa": "Provisa",
    "hasura": "Hasura v2 Community Edition",
    "postgraphile": "PostGraphile v5",
    "constellation": "Constellation (Nhost)",
    "apollo": "Apollo Server + Prisma",
}
PROVISA_SOURCE = "bench-postgresql"
PROVISA_ROLE = "org_admin"
GRAPHQL_PATH = {
    "provisa": "/data/graphql",
    "hasura": "/v1/graphql",
    "postgraphile": "/graphql",
    "constellation": "/v1/graphql",
    "apollo": "/graphql",
}
# The admin secret the compose file starts Constellation with. It has no mode without one: a request
# that does not send it is the public role's, which sees no table. Hasura runs without a secret.
CONSTELLATION_SECRET = "bench-constellation-admin"
# The perf config's sections kept as they are: nothing in them names an object of another source.
# The rest (data products, functions, metrics, tag assignments, webhooks, vector models, mail,
# discovery, telemetry export) name the pet-store and shelter demos' objects or services this
# comparison does not run.
PROVISA_KEPT_SECTIONS = (
    "auth",
    "cache",
    "domains",
    "federation_engine",
    "glossary_terms",
    "naming",
    "roles",
    "server",
)

Row = tuple[Any, ...]
Extract = Callable[[Mapping[str, Any]], list[dict[str, Any]]]


# --------------------------------------------------------------------------------------------
# The forms
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Spelling:
    """One product's text for a form: the query, its variables and how its answer becomes rows of
    the form's columns (``extract``, each row keyed by the form's column names)."""

    query: str
    variables: Mapping[str, Any]
    extract: Extract


@dataclass(frozen=True)
class Form:
    id: str
    description: str
    columns: tuple[str, ...]
    spellings: Mapping[str, Spelling]

    def __post_init__(self) -> None:
        """Constellation serves Hasura's API from Hasura's metadata: it is sent Hasura's text."""
        object.__setattr__(
            self, "spellings", {**self.spellings, "constellation": self.spellings["hasura"]}
        )


def _renamed(record: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    """``record``'s fields as the form's columns: ``names`` maps each column to the field."""
    return {column: record[field] for column, field in names.items()}


def _flat(
    records: Iterable[Mapping[str, Any]],
    parent: Mapping[str, str],
    children: Callable[[Mapping[str, Any]], Iterable[Mapping[str, Any]]],
    child: Mapping[str, str],
) -> list[dict[str, Any]]:
    """A nested answer as rows: one per child, the parent's columns beside it. A parent with no
    child is one row, its child columns None, as a left join gives it."""
    rows: list[dict[str, Any]] = []
    for record in records:
        head = _renamed(record, parent)
        kids = list(children(record))
        if not kids:
            rows.append({**head, **dict.fromkeys(child)})
        rows.extend({**head, **_renamed(kid, child)} for kid in kids)
    return rows


TRIP_ID = 1234
FILTER_LIMIT = 500
NESTED_LIMIT = 100

TRIP_COLUMNS = (
    "trip_id",
    "vendor_id",
    "pickup_zone_id",
    "dropoff_zone_id",
    "passenger_count",
    "trip_distance",
    "fare_amount",
    "total_amount",
)
ZONE_COLUMNS = ("location_id", "zone")
_NESTED_TRIP_COLUMNS = ("trip_id", "vendor_id", "fare_amount")


def camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.capitalize() for p in rest)


def _same(name: str) -> str:
    return name


def _names(columns: Iterable[str], style: Callable[[str], str]) -> dict[str, str]:
    return {c: style(c) for c in columns}


def _fields(columns: Iterable[str], style: Callable[[str], str]) -> str:
    return " ".join(style(c) for c in columns)


def _one_or_none(value: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    return [] if value is None else [value]


def _aggregate_row(count: Any, revenue: Any) -> list[dict[str, Any]]:
    return [{"n": count, "revenue": revenue}]


def forms(zone_id: int) -> tuple[Form, ...]:
    """The four GraphQL forms over the NYC TLC tables (tlc.py), each in every product's syntax:
    a trip by its key, the first ``FILTER_LIMIT`` trips picked up in ``zone_id``, that zone with
    its first ``NESTED_LIMIT`` trips, and the count and fare total of every trip."""
    trip_p, trip_h = _names(TRIP_COLUMNS, camel), _names(TRIP_COLUMNS, _same)
    zone_p, zone_h = _names(ZONE_COLUMNS, camel), _names(ZONE_COLUMNS, _same)
    nest_p = _names(_NESTED_TRIP_COLUMNS, camel)
    nest_h = _names(_NESTED_TRIP_COLUMNS, _same)
    tf_p, tf_h = _fields(TRIP_COLUMNS, camel), _fields(TRIP_COLUMNS, _same)
    zf_p, zf_h = _fields(ZONE_COLUMNS, camel), _fields(ZONE_COLUMNS, _same)
    nf_p, nf_h = _fields(_NESTED_TRIP_COLUMNS, camel), _fields(_NESTED_TRIP_COLUMNS, _same)
    by_trip = {"trip_id": TRIP_ID}
    by_zone = {"zone": zone_id, "n": FILTER_LIMIT}
    nested = {"zone": zone_id, "n": NESTED_LIMIT}
    return (
        Form(
            id="point_lookup",
            description="One trip by its primary key",
            columns=TRIP_COLUMNS,
            spellings={
                "provisa": Spelling(
                    "query($trip_id: Int!) { pb__taxiTrips(where: {tripId: {eq: $trip_id}}) "
                    f"{{ {tf_p} }} }}",
                    by_trip,
                    lambda d: [_renamed(r, trip_p) for r in d["pb__taxiTrips"]],
                ),
                "hasura": Spelling(
                    f"query($trip_id: Int!) {{ taxi_trips_by_pk(trip_id: $trip_id) {{ {tf_h} }} }}",
                    by_trip,
                    lambda d: [_renamed(r, trip_h) for r in _one_or_none(d["taxi_trips_by_pk"])],
                ),
                "postgraphile": Spelling(
                    f"query($trip_id: Int!) {{ taxiTripByTripId(tripId: $trip_id) {{ {tf_p} }} }}",
                    by_trip,
                    lambda d: [_renamed(r, trip_p) for r in _one_or_none(d["taxiTripByTripId"])],
                ),
                "apollo": Spelling(
                    f"query($trip_id: Int!) {{ taxi_trips_by_pk(trip_id: $trip_id) {{ {tf_h} }} }}",
                    by_trip,
                    lambda d: [_renamed(r, trip_h) for r in _one_or_none(d["taxi_trips_by_pk"])],
                ),
            },
        ),
        Form(
            id="filtered_list",
            description=f"The first {FILTER_LIMIT} trips picked up in one zone",
            columns=TRIP_COLUMNS,
            spellings={
                "provisa": Spelling(
                    "query($zone: Int!, $n: Int!) { pb__taxiTrips("
                    "where: {pickupZoneId: {eq: $zone}}, order_by: {tripId: asc}, limit: $n) "
                    f"{{ {tf_p} }} }}",
                    by_zone,
                    lambda d: [_renamed(r, trip_p) for r in d["pb__taxiTrips"]],
                ),
                "hasura": Spelling(
                    "query($zone: Int!, $n: Int!) { taxi_trips("
                    "where: {pickup_zone_id: {_eq: $zone}}, order_by: {trip_id: asc}, limit: $n) "
                    f"{{ {tf_h} }} }}",
                    by_zone,
                    lambda d: [_renamed(r, trip_h) for r in d["taxi_trips"]],
                ),
                "postgraphile": Spelling(
                    "query($zone: Int!, $n: Int!) { allTaxiTrips("
                    "condition: {pickupZoneId: $zone}, orderBy: TRIP_ID_ASC, first: $n) "
                    f"{{ nodes {{ {tf_p} }} }} }}",
                    by_zone,
                    lambda d: [_renamed(r, trip_p) for r in d["allTaxiTrips"]["nodes"]],
                ),
                "apollo": Spelling(
                    "query($zone: Int!, $n: Int!) { taxi_trips("
                    "where: {pickup_zone_id: {equals: $zone}}, order_by: {trip_id: asc}, limit: $n) "
                    f"{{ {tf_h} }} }}",
                    by_zone,
                    lambda d: [_renamed(r, trip_h) for r in d["taxi_trips"]],
                ),
            },
        ),
        Form(
            id="nested_one_to_many",
            description=f"One zone with its first {NESTED_LIMIT} trips",
            columns=ZONE_COLUMNS + _NESTED_TRIP_COLUMNS,
            spellings={
                "provisa": Spelling(
                    "query($zone: Int!, $n: Int!) { "
                    "pb__taxiZones(where: {locationId: {eq: $zone}}) { "
                    f"{zf_p} taxiTrips(order_by: {{tripId: asc}}, limit: $n) {{ {nf_p} }} }} }}",
                    nested,
                    lambda d: _flat(d["pb__taxiZones"], zone_p, lambda r: r["taxiTrips"], nest_p),
                ),
                "hasura": Spelling(
                    "query($zone: Int!, $n: Int!) { "
                    "taxi_zones(where: {location_id: {_eq: $zone}}) { "
                    f"{zf_h} taxi_trips(order_by: {{trip_id: asc}}, limit: $n) {{ {nf_h} }} }} }}",
                    nested,
                    lambda d: _flat(d["taxi_zones"], zone_h, lambda r: r["taxi_trips"], nest_h),
                ),
                "postgraphile": Spelling(
                    "query($zone: Int!, $n: Int!) { "
                    "allTaxiZones(condition: {locationId: $zone}) { nodes { "
                    f"{zf_p} taxiTripsByPickupZoneId(orderBy: TRIP_ID_ASC, first: $n) "
                    f"{{ nodes {{ {nf_p} }} }} }} }} }}",
                    nested,
                    lambda d: _flat(
                        d["allTaxiZones"]["nodes"],
                        zone_p,
                        lambda r: r["taxiTripsByPickupZoneId"]["nodes"],
                        nest_p,
                    ),
                ),
                "apollo": Spelling(
                    "query($zone: Int!, $n: Int!) { "
                    "taxi_zones(where: {location_id: {equals: $zone}}) { "
                    f"{zf_h} taxi_trips(order_by: {{trip_id: asc}}, limit: $n) {{ {nf_h} }} }} }}",
                    nested,
                    lambda d: _flat(d["taxi_zones"], zone_h, lambda r: r["taxi_trips"], nest_h),
                ),
            },
        ),
        Form(
            # Hasura v2 has no grouped aggregate, and PostGraphile's default condition takes only
            # indexed columns, so the aggregate every product spells under its defaults is one
            # over the whole table: one row.
            id="aggregate",
            description="Count and fare total of every trip",
            columns=("n", "revenue"),
            spellings={
                "provisa": Spelling(
                    "query { pb__taxiTripsAggregate { aggregate { count sum { totalAmount } } } }",
                    {},
                    lambda d: _aggregate_row(
                        d["pb__taxiTripsAggregate"]["aggregate"]["count"],
                        d["pb__taxiTripsAggregate"]["aggregate"]["sum"]["totalAmount"],
                    ),
                ),
                "hasura": Spelling(
                    "query { taxi_trips_aggregate { aggregate { count sum { total_amount } } } }",
                    {},
                    lambda d: _aggregate_row(
                        d["taxi_trips_aggregate"]["aggregate"]["count"],
                        d["taxi_trips_aggregate"]["aggregate"]["sum"]["total_amount"],
                    ),
                ),
                "postgraphile": Spelling(
                    "query { allTaxiTrips { totalCount aggregates { sum { totalAmount } } } }",
                    {},
                    lambda d: _aggregate_row(
                        d["allTaxiTrips"]["totalCount"],
                        d["allTaxiTrips"]["aggregates"]["sum"]["totalAmount"],
                    ),
                ),
                "apollo": Spelling(
                    "query { taxi_trips_aggregate { count sum { total_amount } } }",
                    {},
                    lambda d: _aggregate_row(
                        d["taxi_trips_aggregate"]["count"],
                        d["taxi_trips_aggregate"]["sum"]["total_amount"],
                    ),
                ),
            },
        ),
    )


# --------------------------------------------------------------------------------------------
# Comparing answers
# --------------------------------------------------------------------------------------------

_CENT = Decimal("0.01")


def norm(value: Any) -> Any:
    """A value as the products' answers are compared. A number is a Decimal to the cent, whichever
    way it came: PostGraphile sends BigInt and BigFloat as strings, Hasura and Provisa send JSON
    numbers, and a sum sent as a double carries binary noise below the cent. Text that is not a
    number stays text."""
    if value is None or isinstance(value, bool):
        return value
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    return number.quantize(_CENT)


def report_fields(product: str) -> dict[str, str]:
    """How a product is labelled in a report: its name, and whether it is one of the products that
    generate their API or the hand-written-resolver baseline reported apart from them."""
    if product not in PRODUCTS:
        raise ValueError(f"{product!r} is not a product of the comparison: {PRODUCTS}")
    group = "generated API" if product in GENERATED else "hand-written baseline"
    return {"label": LABEL[product], "group": group}


def row_counter(rows: Iterable[Mapping[str, Any]], columns: tuple[str, ...]) -> Counter[Row]:
    return Counter(tuple(norm(row[c]) for c in columns) for row in rows)


@dataclass(frozen=True)
class Endpoints:
    provisa: str
    hasura: str
    postgraphile: str
    apollo: str
    constellation: str

    def url(self, product: str) -> str:
        return getattr(self, product).rstrip("/") + GRAPHQL_PATH[product]


def headers_for(product: str) -> dict[str, str]:
    """The headers of a request in the role every product is compared in: Provisa's role, the
    admin secret of Constellation (an admin there, as every request to Hasura is)."""
    if product == "provisa":
        return {"X-Provisa-Role": PROVISA_ROLE}
    return {"x-hasura-admin-secret": CONSTELLATION_SECRET} if product == "constellation" else {}


def ask(client: httpx.Client, endpoints: Endpoints, product: str, spelling: Spelling) -> Any:
    """One GraphQL request; the answer's ``data``. An answer with errors is a failure."""
    resp = client.post(
        endpoints.url(product),
        json={"query": spelling.query, "variables": dict(spelling.variables)},
        headers=headers_for(product),
    )
    if resp.status_code != 200:
        raise RuntimeError(f"{product}: HTTP {resp.status_code}: {resp.text[:600]}")
    body = resp.json()
    if body.get("errors"):
        raise RuntimeError(f"{product}: {json.dumps(body['errors'])[:600]}")
    return body["data"]


@dataclass(frozen=True)
class Outcome:
    form: str
    rows: Mapping[str, Counter[Row]]

    @property
    def equal(self) -> bool:
        reference = self.rows["provisa"]
        return bool(reference) and all(self.rows[p] == reference for p in PRODUCTS)

    def describe(self) -> str:
        """The generated products first, then the baseline, labelled apart."""
        if self.equal:
            return (
                f"{self.form}: {sum(self.rows['provisa'].values())} rows, equal on every product "
                f"({', '.join(GENERATED)}; baseline {', '.join(LABEL[p] for p in BASELINES)})"
            )
        lines = [f"{self.form}: DIFFERENT"]
        reference = self.rows["provisa"]
        for product in PRODUCTS:
            got = self.rows[product]
            name = product if product in GENERATED else f"baseline {LABEL[product]} ({product})"
            lines.append(
                f"  {name}: {sum(got.values())} rows; "
                f"missing {sorted(reference - got)[:5]}; extra {sorted(got - reference)[:5]}"
            )
        return "\n".join(lines)


def check(endpoints: Endpoints, timeout: float, forms: Iterable[Form]) -> list[Outcome]:
    """Every form on every product, each product's rows."""
    outcomes = []
    with httpx.Client(timeout=timeout) as client:
        for form in forms:
            rows = {
                product: row_counter(
                    form.spellings[product].extract(
                        ask(client, endpoints, product, form.spellings[product])
                    ),
                    form.columns,
                )
                for product in PRODUCTS
            }
            outcomes.append(Outcome(form.id, rows))
    return outcomes


# --------------------------------------------------------------------------------------------
# The products' setup
# --------------------------------------------------------------------------------------------


def apply_hasura_metadata(
    base_url: str, timeout: float = 60.0, metadata_file: Path = HASURA_METADATA
) -> None:
    """Replace Hasura's metadata with the bench's (tracked tables, relationships; ``metadata_file``
    is the TLC tables' by default) and refuse an inconsistent result."""
    metadata = json.loads(metadata_file.read_text())
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(
            f"{base_url.rstrip('/')}/v1/metadata",
            json={"type": "replace_metadata", "version": 2, "args": {"metadata": metadata}},
        )
        resp.raise_for_status()
        resp = client.post(
            f"{base_url.rstrip('/')}/v1/metadata",
            json={"type": "get_inconsistent_metadata", "args": {}},
        )
        resp.raise_for_status()
        body = resp.json()
        if not body.get("is_consistent"):
            raise RuntimeError(f"Hasura metadata is inconsistent: {json.dumps(body)[:600]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provisa", required=True, help="Provisa's base URL")
    parser.add_argument("--hasura", required=True, help="Hasura's base URL")
    parser.add_argument("--postgraphile", required=True, help="PostGraphile's base URL")
    parser.add_argument("--zone", required=True, type=int, help="the pickup zone the forms use")
    parser.add_argument("--apollo", required=True, help="Apollo Server + Prisma's base URL")
    parser.add_argument("--constellation", required=True, help="Constellation's base URL")
    parser.add_argument(
        "--apply-hasura-metadata",
        action="store_true",
        help="replace Hasura's metadata with the bench's before checking",
    )
    args = parser.parse_args(argv)
    if args.apply_hasura_metadata:
        apply_hasura_metadata(args.hasura)
    outcomes = check(
        Endpoints(**{p: getattr(args, p) for p in PRODUCTS}),
        60.0,
        forms(args.zone),
    )
    for outcome in outcomes:
        print(outcome.describe())
    return 0 if all(o.equal for o in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
