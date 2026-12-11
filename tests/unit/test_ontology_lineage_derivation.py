# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 4e7b1d93-2c58-4a06-b8f1-73d0e5a9c2b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE).

- A table whose columns trace by lineage (a view's logical columns, a native definition such as a
  copy its source keeps, an entity hub's build) to columns already grounded elsewhere proposes no
  new term: each such column adds its ref to the term its source column grounds.
- Only a table with no traceable source proposes new terms.
- An entity hub's refs never count as evidence for its own entity.

A real tenant DB through the table repository and the entity groundings reader.
"""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib

import pytest
from sqlalchemy import insert, select

from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    entities,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.entities.groundings import term_groundings

pytestmark = pytest.mark.asyncio


@contextlib.asynccontextmanager
async def _conn(control_plane):
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="shop", description=""))
        await conn.execute_core(insert(sources).values(id="__derived__", type="trino"))
        await conn.execute_core(insert(sources).values(id="wh", type="snowflake", database="SALES"))
        yield conn


async def _terms(conn) -> dict[str, int]:
    return {
        r.name: r.id
        for r in (
            await conn.execute_core(select(glossary_terms.c.name, glossary_terms.c.id))
        ).fetchall()
    }


async def _refs(conn, table_id: int) -> dict[str, int]:
    return {
        r.column_name: r.term_id
        for r in (
            await conn.execute_core(
                select(glossary_term_refs.c.column_name, glossary_term_refs.c.term_id).where(
                    glossary_term_refs.c.table_id == table_id
                )
            )
        ).fetchall()
    }


async def _class_of(conn, table_id: int) -> int | None:
    return (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


def _col(name: str, data_type: str = "varchar", *, key: bool = False) -> Column:
    return Column(name=name, data_type=data_type, visible_to=[], is_primary_key=key)


def _customers(source_id: str = "__derived__") -> Table:
    # a Snowflake table is registered as Snowflake names it: unquoted identifiers upper case
    native = source_id == "wh"
    return Table(
        source_id=source_id,
        domain_id="shop",
        schema_name="PUBLIC" if native else "s",
        table_name="CUSTOMERS" if native else "customers",
        view_sql=None if native else "SELECT 1",
        columns=_customer_columns(upper=native),
    )


def _customer_columns(*, upper: bool) -> list[Column]:
    def named(name: str) -> str:
        return name.upper() if upper else name

    return [
        _col(named("id"), "integer", key=True),
        _col(named("customer_name")),
        _col(named("region")),
    ]


def _view(name: str, sql: str, columns: list[Column]) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="shop",
        schema_name="views",
        table_name=name,
        view_sql=sql,
        columns=columns,
    )


# --- a view over a grounded table --------------------------------------------------------------


async def test_a_view_over_a_grounded_table_adds_its_refs_and_proposes_no_term(control_plane):
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        before = await _terms(conn)
        view = await table_repo.upsert(
            conn,
            _view(
                "view_customer_regions",
                "SELECT c.id, c.region AS area, UPPER(c.customer_name) AS shout "
                'FROM "shop"."customers" AS c',
                [_col("id", "integer", key=True), _col("area"), _col("shout")],
            ),
        )
        # each traced column is on its source column's term; the computed one traces to nothing
        assert await _refs(conn, view) == {"id": source["id"], "area": source["region"]}
        # no new term: no Class of its own, no Property from its column names
        assert await _terms(conn) == before
        assert await _class_of(conn, view) is None


async def test_a_view_joining_grounded_tables_traces_each_column_to_its_own_table(control_plane):
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        orders = await table_repo.upsert(
            conn,
            _view(
                "orders",
                "SELECT 1 AS order_id",
                [
                    _col("order_id", "integer", key=True),
                    _col("customer_id", "integer"),
                    _col("channel"),
                ],
            ),
        )
        by_customer = await _refs(conn, customers)
        by_order = await _refs(conn, orders)
        before = await _terms(conn)
        view = await table_repo.upsert(
            conn,
            _view(
                "view_order_regions",
                "SELECT o.order_id AS sale_id, o.channel AS sales_channel, c.region AS customer_area "
                'FROM "shop"."orders" AS o '
                'JOIN "shop"."customers" AS c ON c.id = o.customer_id',
                [_col("sale_id", "integer"), _col("sales_channel"), _col("customer_area")],
            ),
        )
        # renamed on the way, each column is still its own table's
        assert await _refs(conn, view) == {
            "sale_id": by_order["order_id"],
            "sales_channel": by_order["channel"],
            "customer_area": by_customer["region"],
        }
        assert await _terms(conn) == before


# --- a copy -------------------------------------------------------------------------------------


async def test_a_view_copying_a_grounded_table_proposes_no_term(control_plane):
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        before = await _terms(conn)
        copy = await table_repo.upsert(
            conn,
            _view(
                "customer_copy",
                'SELECT * FROM "shop"."customers"',
                [_col("id", "integer", key=True), _col("customer_name"), _col("region")],
            ),
        )
        assert await _refs(conn, copy) == source
        assert await _terms(conn) == before
        assert await _class_of(conn, copy) is None


async def test_a_copy_its_source_keeps_proposes_no_term(control_plane):
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers("wh"))
        source = await _refs(conn, customers)
        before = await _terms(conn)
        replica = await table_repo.upsert(
            conn,
            Table(
                source_id="wh",
                domain_id="shop",
                schema_name="PUBLIC",
                table_name="CUSTOMERS_REPLICA",
                source_definition=(
                    "create or replace dynamic table CUSTOMERS_REPLICA target_lag = '1 minute' "
                    "warehouse = WH as select ID, CUSTOMER_NAME, REGION from CUSTOMERS"
                ),
                columns=_customer_columns(upper=True),
            ),
        )
        assert await _refs(conn, replica) == source
        assert await _terms(conn) == before
        assert await _class_of(conn, replica) is None


# --- no traceable source -----------------------------------------------------------------------


async def test_a_table_with_no_traceable_source_still_proposes(control_plane):
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        names = {
            n
            for n, t in (await _terms(conn)).items()
            if t in (await _refs(conn, customers)).values()
        }
        assert {"customer", "region"} <= names
        assert await _class_of(conn, customers) is not None


async def test_a_view_whose_columns_are_all_computed_proposes_its_own_terms(control_plane):
    async with _conn(control_plane) as conn:
        await table_repo.upsert(conn, _customers())
        before = await _terms(conn)
        view = await table_repo.upsert(
            conn,
            _view(
                "view_region_counts",
                "SELECT UPPER(c.region) AS region_code, COUNT(*) AS customer_count "
                'FROM "shop"."customers" AS c GROUP BY UPPER(c.region)',
                [_col("region_code"), _col("customer_count", "bigint")],
            ),
        )
        assert set(await _refs(conn, view)) == {"region_code", "customer_count"}
        assert set(await _terms(conn)) - set(before)


# --- an entity hub -----------------------------------------------------------------------------


async def test_a_hubs_refs_are_not_evidence_for_its_own_entity(control_plane):
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        entity_term = await _class_of(conn, customers)
        assert entity_term is not None
        await conn.execute_core(insert(entities).values(name="customer", term_id=entity_term))
        before = await _terms(conn)
        hub = await table_repo.upsert(
            conn,
            _view(
                "customer_hub",
                'SELECT h.hub_key, h.display_name FROM "entities"."customer" AS h',
                [_col("hub_key", key=True), _col("display_name")],
            ),
        )
        # the hub's columns are built from the entity's groundings: they trace to its term
        assert await _refs(conn, hub) == {"hub_key": entity_term, "display_name": entity_term}
        assert await _terms(conn) == before
        evidence = {
            (g["table_id"], g["column_name"]) for g in await term_groundings(conn, [entity_term])
        }
        assert (customers, "id") in evidence
        assert not {t for t, _ in evidence} & {hub}


# --- a traced ref on a Class -------------------------------------------------------------------


async def test_a_view_column_traced_to_a_class_key_does_not_make_the_class_a_property(
    control_plane,
):
    """A view column carrying a grounded table's key unchanged holds its ref on the term the key
    grounds (DERIVED BY LINEAGE). It refers to that Class's rows as the key does, so the Class
    still grounds its table: the view's column is no value column of the Class."""
    from provisa.core.repositories import glossary as glossary_repo

    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        customer = await _class_of(conn, customers)
        assert customer is not None
        await table_repo.upsert(
            conn,
            _view(
                "orders",
                "SELECT 1 AS order_id",
                [_col("order_id", "integer", key=True), _col("customer_id", "integer")],
            ),
        )
        # a join and an aggregate: the view does not keep its input's rows one for one, so the
        # key it carries is no key of the view
        view = await table_repo.upsert(
            conn,
            _view(
                "view_slow_customers",
                "SELECT c.id AS visitor, COUNT(o.order_id) AS visits "
                'FROM "shop"."customers" AS c '
                'LEFT JOIN "shop"."orders" AS o ON o.customer_id = c.id GROUP BY c.id',
                [_col("visitor", "integer"), _col("visits", "bigint")],
            ),
        )
        # named for nothing the Class is, the column is still the key it carries
        assert (await _refs(conn, view))["visitor"] == customer
        # a configuration's statement of the same Class, as a demo load makes it
        await glossary_repo.declare_class_terms(conn, {customers: customer})
        await glossary_repo.refuse_class_on_property_held(conn, customer)
        offered = {
            r["table_id"]: r["blocking"] for r in await glossary_repo.class_tables(conn, customer)
        }
        assert offered[customers] == []
        assert await _class_of(conn, customers) == customer


async def test_a_traced_ref_left_on_another_class_moves_to_its_sources_term(control_plane):
    """A traced column's ref placed while its source column was on another term (a one-to-one's
    target, before its own table was grounded) is placed again on the term its source grounds now
    when a configuration declares that other term a Class: it is no value column of it."""
    from provisa.core.repositories import glossary as glossary_repo

    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        customer = await _class_of(conn, customers)
        orders = await table_repo.upsert(
            conn,
            _view(
                "orders",
                "SELECT 1 AS order_id",
                [_col("order_id", "integer", key=True), _col("customer_id", "integer")],
            ),
        )
        order = await _class_of(conn, orders)
        assert customer is not None and order is not None and order != customer
        view = await table_repo.upsert(
            conn,
            _view(
                "view_slow_customers",
                "SELECT c.id AS visitor, COUNT(o.order_id) AS visits "
                'FROM "shop"."customers" AS c '
                'LEFT JOIN "shop"."orders" AS o ON o.customer_id = c.id GROUP BY c.id',
                [_col("visitor", "integer"), _col("visits", "bigint")],
            ),
        )
        # the ref as an earlier sync left it, on the term its source column was on then
        await conn.execute_core(
            glossary_term_refs.update()
            .where(
                (glossary_term_refs.c.table_id == view)
                & (glossary_term_refs.c.column_name == "visitor")
            )
            .values(term_id=order)
        )
        await glossary_repo.declare_class_terms(conn, {orders: order})
        assert (await _refs(conn, view))["visitor"] == customer
        assert await _class_of(conn, orders) == order


# --- a view or copy registered before its source was grounded ---------------------------------


async def test_a_view_registered_before_its_source_moves_onto_the_sources_terms(control_plane):
    """(Amended 2026-12-09) A view registered before its source was grounded proposed its own
    terms then; once the source syncs, the view is resynced and its refs move onto the source's
    terms, and the terms it proposed go."""
    async with _conn(control_plane) as conn:
        view = await table_repo.upsert(
            conn,
            _view(
                "view_customer_regions",
                'SELECT c.id, c.region AS area FROM "shop"."customers" AS c',
                [_col("id", "integer"), _col("area")],
            ),
        )
        proposed = set((await _refs(conn, view)).values())
        assert proposed
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        assert await _refs(conn, view) == {"id": source["id"], "area": source["region"]}
        assert not proposed & set((await _terms(conn)).values())
        # the draft Class it proposed for itself is withdrawn with them
        assert await _class_of(conn, view) is None


async def test_a_copy_registered_before_its_source_moves_onto_the_sources_terms(control_plane):
    async with _conn(control_plane) as conn:
        replica = await table_repo.upsert(
            conn,
            Table(
                source_id="wh",
                domain_id="shop",
                schema_name="PUBLIC",
                table_name="CUSTOMERS_REPLICA",
                source_definition=(
                    "create or replace dynamic table CUSTOMERS_REPLICA target_lag = '1 minute' "
                    "warehouse = WH as select ID, CUSTOMER_NAME, REGION from CUSTOMERS"
                ),
                columns=[_col("ID", "integer"), _col("CUSTOMER_NAME"), _col("REGION")],
            ),
        )
        assert await _refs(conn, replica)
        customers = await table_repo.upsert(conn, _customers("wh"))
        assert await _refs(conn, replica) == await _refs(conn, customers)


async def test_a_view_of_a_view_registered_first_resyncs_once_each(control_plane, monkeypatch):
    """A view of a view, both registered before their source: the source's sync resyncs the
    view it reads first, then the view reading that one, each once."""
    from provisa.core.repositories import glossary as glossary_repo

    async with _conn(control_plane) as conn:
        inner = await table_repo.upsert(
            conn,
            _view(
                "customer_areas",
                'SELECT c.id, c.region AS area FROM "shop"."customers" AS c',
                [_col("id", "integer"), _col("area")],
            ),
        )
        outer = await table_repo.upsert(
            conn,
            _view(
                "customer_zones",
                'SELECT a.area AS zone FROM "shop"."customer_areas" AS a',
                [_col("zone")],
            ),
        )
        resynced: list[int] = []
        real = glossary_repo._resync_refs

        async def counted(conn, table_id):
            resynced.append(table_id)
            await real(conn, table_id)

        monkeypatch.setattr(glossary_repo, "_resync_refs", counted)
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        assert resynced == [inner, outer]
        assert await _refs(conn, inner) == {"id": source["id"], "area": source["region"]}
        assert await _refs(conn, outer) == {"zone": source["region"]}


# --- a ref a person placed on an untraced column (REQ-1387, amended 2026-12-10) ----------------


async def test_a_term_drafted_on_an_untraced_view_column_survives_the_views_resync(control_plane):
    """A term a person grounds on a column keeps that ref when the table is resynced, including
    a column of a table derived by lineage that traces to no source column."""
    from provisa.core.repositories import glossary as glossary_repo

    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        shout = _col("shout")
        shout.description = "The customer's name, upper-cased for printed labels."
        view = await table_repo.upsert(
            conn,
            _view(
                "view_customer_regions",
                "SELECT c.id, c.region AS area, UPPER(c.customer_name) AS shout "
                'FROM "shop"."customers" AS c',
                [_col("id", "integer", key=True), _col("area"), shout],
            ),
        )
        assert "shout" not in await _refs(conn, view)
        drafted = await glossary_repo.draft_term_from_description(conn, view, "shout")
        await glossary_repo.resync_table_refs(conn, view)
        assert (await _refs(conn, view))["shout"] == drafted["id"]
        # the source's sync resyncs the view it feeds; the placed ref is kept there too
        await table_repo.upsert(conn, _customers())
        refs = await _refs(conn, view)
        source = await _refs(conn, customers)
        assert refs == {"id": source["id"], "area": source["region"], "shout": drafted["id"]}


async def test_a_derived_ref_on_an_untraced_view_column_still_departs_on_resync(control_plane):
    """A ref sync derived itself (a blank draft) on a column that traces to nothing is dropped
    when the view, registered before its source, is resynced onto the source's terms."""
    async with _conn(control_plane) as conn:
        view = await table_repo.upsert(
            conn,
            _view(
                "view_customer_regions",
                "SELECT c.id, c.region AS area, UPPER(c.customer_name) AS shout "
                'FROM "shop"."customers" AS c',
                [_col("id", "integer"), _col("area"), _col("shout")],
            ),
        )
        derived = (await _refs(conn, view))["shout"]
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        assert await _refs(conn, view) == {"id": source["id"], "area": source["region"]}
        assert derived not in set((await _terms(conn)).values())


# --- a keyed view of its own grain (amended 2026-12-10, A KEYED VIEW PROPOSES ITS CLASS) --------


def _sales_territories() -> Table:
    # keyed by a column carried from customers that is no key of customers: a grain of its own
    return _view(
        "view_sales_territories",
        'SELECT c.region, COUNT(*) AS customer_count FROM "shop"."customers" AS c '
        "GROUP BY c.region",
        [_col("region", key=True), _col("customer_count", "bigint")],
    )


async def test_a_view_keyed_by_a_carried_column_proposes_its_class(control_plane):
    """A view whose key is carried through from its source is a grain of its own and proposes its
    Class (view_slowest_pages proposes "slowest page"). Its carried and computed columns still
    propose no term: the key's ref is on the term its source column grounds."""
    async with _conn(control_plane) as conn:
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        before = await _terms(conn)
        view = await table_repo.upsert(conn, _sales_territories())
        after = await _terms(conn)
        assert set(after) - set(before) == {"sales territory"}
        assert await _class_of(conn, view) == after["sales territory"]
        assert await _refs(conn, view) == {"region": source["region"]}


async def test_a_keyed_view_registered_before_its_source_keeps_its_class(control_plane):
    """Resynced onto its source's terms, a view of its own grain keeps the Class it proposed; its
    columns' own drafts depart."""
    async with _conn(control_plane) as conn:
        view = await table_repo.upsert(conn, _sales_territories())
        drafted = await _class_of(conn, view)
        assert drafted is not None
        customers = await table_repo.upsert(conn, _customers())
        source = await _refs(conn, customers)
        assert await _class_of(conn, view) == drafted
        assert (await _terms(conn))["sales territory"] == drafted
        assert await _refs(conn, view) == {"region": source["region"]}
        assert "customer count" not in await _terms(conn)
