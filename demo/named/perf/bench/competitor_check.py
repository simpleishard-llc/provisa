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

Each product serves ``orders`` and ``order_items`` and their one relationship (each order's line
items) under its own default naming:

* Provisa: the perf demo's own config, cut to its one PostgreSQL source (``provisa_config``), so
  the names are the bench's (``pb__orders``, ``orderItems``; see queries.py).
* Hasura: tables tracked by ``competitors/hasura/metadata.json`` (``orders``, ``orders_by_pk``,
  ``orders_aggregate``; relationships ``order_items`` and ``order``, the names Hasura suggests
  for the foreign key).
* PostGraphile: the Amber preset plus @graphile/pg-aggregates (``allOrders``,
  ``orderByOrderId``, ``orderItemsByOrderId``), its relationship from the smart tag in
  ``competitors/postgraphile/postgraphile.tags.json5``.
* Apollo Server + Prisma (``competitors/apollo``): the Prisma models ``prisma db pull`` reads from
  the database (``orders``, ``order_items``), served by hand-written resolvers under the models'
  names (``orders``, ``orders_by_pk``, ``orders_aggregate``; relations ``order_items`` and
  ``order``, which ``relate.mjs`` adds to the introspected schema).

A form's answer is reduced to rows of the form's columns (a nested answer to one row per child,
its parent's columns beside the child's) with every value normalised (``norm``), and the
row multisets must be equal and not empty. No timing: a form is timed only once it passes here.

Usage, against a running stack (``docker compose --profile competitors up -d`` and a Provisa
server on the config ``provisa_config`` writes)::

    python competitor_check.py --provisa http://127.0.0.1:8001 \\
        --hasura http://127.0.0.1:28181 --postgraphile http://127.0.0.1:25678 \\
        --apollo http://127.0.0.1:24000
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
HASURA_METADATA = COMPETITORS / "hasura" / "metadata.json"

# The products that generate their GraphQL API from the database, and the hand-written-resolver
# baseline reported apart from them (REQ-2396).
GENERATED = ("provisa", "hasura", "postgraphile")
BASELINES = ("apollo",)
PRODUCTS = GENERATED + BASELINES
LABEL = {
    "provisa": "Provisa",
    "hasura": "Hasura v2 Community Edition",
    "postgraphile": "PostGraphile v5",
    "apollo": "Apollo Server + Prisma",
}
PROVISA_SOURCE = "bench-postgresql"
PROVISA_RELATIONSHIP = "bench-orders-items"
PROVISA_ROLE = "org_admin"
GRAPHQL_PATH = {
    "provisa": "/data/graphql",
    "hasura": "/v1/graphql",
    "postgraphile": "/graphql",
    "apollo": "/graphql",
}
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


ORDER_ID, CUSTOMER_ID = 1234, 42

_ORDER_COLUMNS = ("order_id", "customer_id", "region", "status", "amount")
_PROVISA_ORDER = {
    "order_id": "orderId",
    "customer_id": "customerId",
    "region": "region",
    "status": "status",
    "amount": "amount",
}
_HASURA_ORDER = {c: c for c in _ORDER_COLUMNS}
_POSTGRAPHILE_ORDER = _PROVISA_ORDER

_NESTED_PARENT = ("order_id", "amount")
_NESTED_CHILD = ("item_id", "sku", "quantity")
_CAMEL = {
    "order_id": "orderId",
    "amount": "amount",
    "item_id": "itemId",
    "sku": "sku",
    "quantity": "quantity",
}


def _sub(names: Mapping[str, str], columns: Iterable[str]) -> dict[str, str]:
    return {c: names[c] for c in columns}


def _one_or_none(value: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    return [] if value is None else [value]


FORMS: tuple[Form, ...] = (
    Form(
        id="point_lookup",
        description="One order by its primary key",
        columns=_ORDER_COLUMNS,
        spellings={
            # queries.py's point_lookup text, as the bench sends it.
            "provisa": Spelling(
                """
                query($order_id: Int!) {
                  pb__orders(where: {orderId: {eq: $order_id}}) {
                    orderId customerId region status amount
                  }
                }
                """,
                {"order_id": ORDER_ID},
                lambda d: [_renamed(r, _PROVISA_ORDER) for r in d["pb__orders"]],
            ),
            "hasura": Spelling(
                """
                query($order_id: bigint!) {
                  orders_by_pk(order_id: $order_id) {
                    order_id customer_id region status amount
                  }
                }
                """,
                {"order_id": ORDER_ID},
                lambda d: [_renamed(r, _HASURA_ORDER) for r in _one_or_none(d["orders_by_pk"])],
            ),
            # BigInt is a string on the wire in PostGraphile.
            "postgraphile": Spelling(
                """
                query($order_id: BigInt!) {
                  orderByOrderId(orderId: $order_id) {
                    orderId customerId region status amount
                  }
                }
                """,
                {"order_id": str(ORDER_ID)},
                lambda d: [
                    _renamed(r, _POSTGRAPHILE_ORDER) for r in _one_or_none(d["orderByOrderId"])
                ],
            ),
            # Its BigInt scalar takes a number or a string and sends a string.
            "apollo": Spelling(
                """
                query($order_id: BigInt!) {
                  orders_by_pk(order_id: $order_id) {
                    order_id customer_id region status amount
                  }
                }
                """,
                {"order_id": ORDER_ID},
                lambda d: [_renamed(r, _HASURA_ORDER) for r in _one_or_none(d["orders_by_pk"])],
            ),
        },
    ),
    Form(
        id="filtered_list",
        description="Every order of one customer",
        columns=_ORDER_COLUMNS,
        spellings={
            "provisa": Spelling(
                """
                query($customer_id: Int!) {
                  pb__orders(where: {customerId: {eq: $customer_id}}) {
                    orderId customerId region status amount
                  }
                }
                """,
                {"customer_id": CUSTOMER_ID},
                lambda d: [_renamed(r, _PROVISA_ORDER) for r in d["pb__orders"]],
            ),
            "hasura": Spelling(
                """
                query($customer_id: bigint!) {
                  orders(where: {customer_id: {_eq: $customer_id}}) {
                    order_id customer_id region status amount
                  }
                }
                """,
                {"customer_id": CUSTOMER_ID},
                lambda d: [_renamed(r, _HASURA_ORDER) for r in d["orders"]],
            ),
            "postgraphile": Spelling(
                """
                query($customer_id: BigInt!) {
                  allOrders(condition: {customerId: $customer_id}) {
                    nodes { orderId customerId region status amount }
                  }
                }
                """,
                {"customer_id": str(CUSTOMER_ID)},
                lambda d: [_renamed(r, _POSTGRAPHILE_ORDER) for r in d["allOrders"]["nodes"]],
            ),
            "apollo": Spelling(
                """
                query($customer_id: BigInt!) {
                  orders(where: {customer_id: $customer_id}) {
                    order_id customer_id region status amount
                  }
                }
                """,
                {"customer_id": CUSTOMER_ID},
                lambda d: [_renamed(r, _HASURA_ORDER) for r in d["orders"]],
            ),
        },
    ),
    Form(
        id="nested_one_to_many",
        description="One customer's orders, each with its line items",
        columns=_NESTED_PARENT + _NESTED_CHILD,
        spellings={
            "provisa": Spelling(
                """
                query($customer_id: Int!) {
                  pb__orders(where: {customerId: {eq: $customer_id}}) {
                    orderId amount
                    orderItems { itemId sku quantity }
                  }
                }
                """,
                {"customer_id": CUSTOMER_ID},
                lambda d: _flat(
                    d["pb__orders"],
                    _sub(_CAMEL, _NESTED_PARENT),
                    lambda r: r["orderItems"],
                    _sub(_CAMEL, _NESTED_CHILD),
                ),
            ),
            "hasura": Spelling(
                """
                query($customer_id: bigint!) {
                  orders(where: {customer_id: {_eq: $customer_id}}) {
                    order_id amount
                    order_items { item_id sku quantity }
                  }
                }
                """,
                {"customer_id": CUSTOMER_ID},
                lambda d: _flat(
                    d["orders"],
                    {c: c for c in _NESTED_PARENT},
                    lambda r: r["order_items"],
                    {c: c for c in _NESTED_CHILD},
                ),
            ),
            "postgraphile": Spelling(
                """
                query($customer_id: BigInt!) {
                  allOrders(condition: {customerId: $customer_id}) {
                    nodes {
                      orderId amount
                      orderItemsByOrderId { nodes { itemId sku quantity } }
                    }
                  }
                }
                """,
                {"customer_id": str(CUSTOMER_ID)},
                lambda d: _flat(
                    d["allOrders"]["nodes"],
                    _sub(_CAMEL, _NESTED_PARENT),
                    lambda r: r["orderItemsByOrderId"]["nodes"],
                    _sub(_CAMEL, _NESTED_CHILD),
                ),
            ),
            "apollo": Spelling(
                """
                query($customer_id: BigInt!) {
                  orders(where: {customer_id: $customer_id}) {
                    order_id amount
                    order_items { item_id sku quantity }
                  }
                }
                """,
                {"customer_id": CUSTOMER_ID},
                lambda d: _flat(
                    d["orders"],
                    {c: c for c in _NESTED_PARENT},
                    lambda r: r["order_items"],
                    {c: c for c in _NESTED_CHILD},
                ),
            ),
        },
    ),
    Form(
        # Hasura v2 has no grouped aggregate, and PostGraphile's default condition takes only
        # indexed columns, so the aggregate every product spells under its defaults is one over the
        # whole table: one row (queries.py's single_source_aggregation scans the same rows).
        id="aggregate",
        description="Count and revenue of every order",
        columns=("n", "revenue"),
        spellings={
            "provisa": Spelling(
                "query { pb__ordersAggregate { aggregate { count sum { amount } } } }",
                {},
                lambda d: [
                    {
                        "n": d["pb__ordersAggregate"]["aggregate"]["count"],
                        "revenue": d["pb__ordersAggregate"]["aggregate"]["sum"]["amount"],
                    }
                ],
            ),
            "hasura": Spelling(
                "query { orders_aggregate { aggregate { count sum { amount } } } }",
                {},
                lambda d: [
                    {
                        "n": d["orders_aggregate"]["aggregate"]["count"],
                        "revenue": d["orders_aggregate"]["aggregate"]["sum"]["amount"],
                    }
                ],
            ),
            "postgraphile": Spelling(
                "query { allOrders { totalCount aggregates { sum { amount } } } }",
                {},
                lambda d: [
                    {
                        "n": d["allOrders"]["totalCount"],
                        "revenue": d["allOrders"]["aggregates"]["sum"]["amount"],
                    }
                ],
            ),
            "apollo": Spelling(
                "query { orders_aggregate { count sum { amount } } }",
                {},
                lambda d: [
                    {
                        "n": d["orders_aggregate"]["count"],
                        "revenue": d["orders_aggregate"]["sum"]["amount"],
                    }
                ],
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

    def url(self, product: str) -> str:
        return getattr(self, product).rstrip("/") + GRAPHQL_PATH[product]


def ask(client: httpx.Client, endpoints: Endpoints, product: str, spelling: Spelling) -> Any:
    """One GraphQL request; the answer's ``data``. An answer with errors is a failure."""
    headers = {"X-Provisa-Role": PROVISA_ROLE} if product == "provisa" else {}
    resp = client.post(
        endpoints.url(product),
        json={"query": spelling.query, "variables": dict(spelling.variables)},
        headers=headers,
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


def check(
    endpoints: Endpoints, timeout: float = 60.0, forms: Iterable[Form] = FORMS
) -> list[Outcome]:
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
    is the orders' by default) and refuse an inconsistent result."""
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


def provisa_config(perf_config: Mapping[str, Any]) -> dict[str, Any]:
    """The perf demo's config cut to its one PostgreSQL source: that source, its tables and the
    relationship between them, so Provisa reads the database the other products read on the
    direct path, under the bench's own names."""
    sources = [s for s in perf_config["sources"] if s["id"] == PROVISA_SOURCE]
    tables = [t for t in perf_config["tables"] if t["source_id"] == PROVISA_SOURCE]
    relationships = [r for r in perf_config["relationships"] if r["id"] == PROVISA_RELATIONSHIP]
    if len(sources) != 1 or len(tables) != 2 or len(relationships) != 1:
        raise ValueError(
            f"the perf config no longer has one {PROVISA_SOURCE} source with orders and "
            f"order_items and {PROVISA_RELATIONSHIP}: {len(sources)} sources, {len(tables)} "
            f"tables, {len(relationships)} relationships"
        )
    kept = {k: perf_config[k] for k in PROVISA_KEPT_SECTIONS if k in perf_config}
    return {**kept, "sources": sources, "tables": tables, "relationships": relationships}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provisa", required=True, help="Provisa's base URL")
    parser.add_argument("--hasura", required=True, help="Hasura's base URL")
    parser.add_argument("--postgraphile", required=True, help="PostGraphile's base URL")
    parser.add_argument("--apollo", required=True, help="Apollo Server + Prisma's base URL")
    parser.add_argument(
        "--apply-hasura-metadata",
        action="store_true",
        help="replace Hasura's metadata with the bench's before checking",
    )
    args = parser.parse_args(argv)
    if args.apply_hasura_metadata:
        apply_hasura_metadata(args.hasura)
    outcomes = check(Endpoints(args.provisa, args.hasura, args.postgraphile, args.apollo))
    for outcome in outcomes:
        print(outcome.describe())
    return 0 if all(o.equal for o in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
