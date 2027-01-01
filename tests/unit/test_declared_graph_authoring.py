# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2b61f4-0c9e-4837-a5d8-f3b04e1c2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: CREATE and DROP PROPERTY GRAPH over a control plane of the test's own: who may make a
graph, what becomes of one that is asked for, what it is kept as, and what holds the tables beneath
it."""

# Requirements: REQ-2515, REQ-1140, REQ-1327, REQ-1531

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select

import provisa.api.app as app_mod
from provisa.api import property_graphs
from provisa.api.errors import ApiError
from provisa.compiler.definitions import NotAvailableHere
from provisa.core.repositories import integrity
from provisa.core.repositories import property_graph as graph_repo
from provisa.core.schema_org import (
    creation_requests,
    domains,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.gql.pgq.declared import DeclaredGraphs, declared_graph
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.function_call import maybe_invoke_registered_function
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import CUSTOMERS, PEOPLE, ROLE
from tests.unit.test_graph_table_rows import _answer, engine  # noqa: F401 -- a fixture

AUTHOR = ("create_view", "create_relationship", "full_results")
GRAPH = (
    "CREATE PROPERTY GRAPH sales.g VERTEX TABLES (sales.customers, sales.orders) "
    "EDGE TABLES (sales.orders AS placed SOURCE KEY (id) REFERENCES orders (id) "
    "DESTINATION customers NO PROPERTIES)"
)
#: An edge over a join no relationship makes: a name to a name.
UNREGISTERED = (
    "CREATE PROPERTY GRAPH sales.n VERTEX TABLES (sales.customers, sales.products) EDGE TABLES "
    "(sales.products AS alike SOURCE KEY (id) REFERENCES products (id) "
    "DESTINATION KEY (price) REFERENCES customers (id) NO PROPERTIES)"
)
READ = "SELECT * FROM GRAPH_TABLE (sales.g MATCH (c IS customers) COLUMNS (c.name)) AS t"


async def _fill(conn) -> None:
    """The model of :mod:`graph_table_model`, as the store holds it, by the ids it has there."""
    for source in ("pg", "lake"):
        await conn.execute_core(insert(sources).values(id=source, type="postgresql"))
    for domain in ("sales", "hr", "crm", "ontology"):
        held = await conn.execute_core(select(domains.c.id).where(domains.c.id == domain))
        if held.fetchone() is None:
            await conn.execute_core(insert(domains).values(id=domain))
    for table in model.tables():
        given = {k: table[k] for k in ("id", "source_id", "domain_id", "schema_name", "table_name")}
        await conn.execute_core(insert(registered_tables).values(**given))
        for column in table["columns"]:
            kept = ("column_name", "data_type", "alias", "visible_to", "is_primary_key")
            await conn.execute_core(
                insert(table_columns).values(table_id=table["id"], **{k: column[k] for k in kept})
            )
    for rel in model.RELATIONSHIPS:
        given = {
            k: v for k, v in rel.items() if k in relationships.c and k not in ("graphql_alias",)
        }
        await conn.execute_core(insert(relationships).values(relation_kind="identity", **given))


@pytest.fixture
async def author(control_plane, monkeypatch):
    """Acts as a role of the given rights over the model; each change is read back as a build reads
    it. Calls a statement with ``author(sql, **rights)``."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await _fill(conn)

    async def request_of(state, role):
        identity = SimpleNamespace(user_id="ada", roles=[role], acting_roles=[role])
        return SimpleNamespace(
            state=SimpleNamespace(identity=identity, role=role, active_org_id="default")
        )

    async def rebuilt() -> None:
        async with db.acquire() as conn:
            kept = await graph_repo.list_all(conn)
        st = app_mod.state
        st.property_graphs = DeclaredGraphs(
            [declared_graph(g) for g in kept], st.view_context, st.tables
        )

    def acting(**rights):
        rights.setdefault("capabilities", AUTHOR)
        st = model.state(**rights)
        st.model_db = db
        st.roles[ROLE]["own_domain_access"] = st.roles[ROLE]["domain_access"]
        monkeypatch.setattr(app_mod, "state", st)
        return st

    async def not_told(*_args) -> None:
        """Who is mailed of a request is REQ-2216's own tests."""

    monkeypatch.setattr("provisa.api.admin.request_queue.tell_members", not_told)
    monkeypatch.setattr("provisa.api.data_change_commands.caller_request", request_of)
    monkeypatch.setattr(app_mod, "_rebuild_schemas", rebuilt)

    async def call(sql: str, **rights):
        st = acting(**rights)
        await rebuilt()
        return await maybe_invoke_registered_function(ClientStatement(sql), ROLE, st)

    async def asked() -> list[tuple[str, str, dict]]:
        async with db.acquire() as conn:
            found = await conn.execute_core(
                select(
                    creation_requests.c.request_type,
                    creation_requests.c.capability,
                    creation_requests.c.payload,
                ).order_by(creation_requests.c.id)
            )
        return [tuple(r) for r in found.fetchall()]

    async def kept() -> list[str]:
        async with db.acquire() as conn:
            return [g["name"] for g in await graph_repo.list_all(conn)]

    call.db, call.asked, call.kept, call.acting, call.rebuilt = db, asked, kept, acting, rebuilt
    return call


async def test_a_graph_is_made_read_and_dropped(author, engine):  # noqa: F811
    answer = await author(GRAPH)
    assert (answer.rows, answer.column_names) == ([], [])
    assert await author.kept() == ["sales.g"]
    assert (await _answer(engine, READ))[1] == [("Ada",), ("Bo",), ("Cy",)]
    await author("DROP PROPERTY GRAPH sales.g")
    assert await author.kept() == []
    with pytest.raises(NotAvailableHere, match="no property graph"):
        await _answer(engine, READ)


async def test_a_graph_made_again_with_another_body_is_read_by_it(author, engine):  # noqa: F811
    await author(GRAPH)
    await _answer(engine, READ)
    await author("DROP PROPERTY GRAPH sales.g")
    await author("CREATE PROPERTY GRAPH sales.g VERTEX TABLES (crm.customers)")
    assert (await _answer(engine, READ))[1] == [("Gus",), ("Hal",)]


async def test_it_is_kept_with_every_part_written(author):
    await author(GRAPH)
    async with author.db.acquire() as conn:
        held = await graph_repo.get(conn, "sales.g")
    assert held["domain_id"] == "sales"
    assert held["definition"] == (
        'CREATE PROPERTY GRAPH "sales"."g" VERTEX TABLES ("sales"."customers" AS "customers" KEY '
        '("id") LABEL "customers" PROPERTIES ("id" AS "id", "name" AS "name", "region" AS '
        '"region"), "sales"."orders" AS "orders" KEY ("id") LABEL "orders" PROPERTIES ("id" AS '
        '"id", "customer_id" AS "customer_id", "taken_by" AS "taken_by", "total" AS "total")) '
        'EDGE TABLES ("sales"."orders" AS "placed" KEY ("id") SOURCE KEY ("id") REFERENCES '
        '"orders" ("id") DESTINATION KEY ("customer_id") REFERENCES "customers" ("id") LABEL '
        '"placed" NO PROPERTIES)'
    )


async def test_a_name_taken_is_refused_and_the_graph_there_is_left(author):
    await author(GRAPH)
    with pytest.raises(NotAvailableHere, match="already"):
        await author("CREATE PROPERTY GRAPH sales.g VERTEX TABLES (crm.customers)")
    async with author.db.acquire() as conn:
        assert "orders" in (await graph_repo.get(conn, "sales.g"))["definition"]


@pytest.mark.parametrize(
    ("sql", "says"),
    [
        (GRAPH.replace("sales.g", "g"), "a graph is made in a domain"),
        (GRAPH.replace("sales.g", "nowhere.g"), "there is no domain nowhere"),
        (GRAPH.replace("sales.g", "sales.provisa_graph"), "registered model's own graph"),
        (GRAPH.replace("sales.g", 'sales."provisa_graph"'), "registered model's own graph"),
        (GRAPH.replace("sales.g", "provisa_graph"), "registered model's own graph"),
        (GRAPH.replace("sales.customers", "sales.nothing"), "no table this role reads"),
        ("DROP PROPERTY GRAPH sales.none", "no property graph"),
        ("DROP PROPERTY GRAPH provisa_graph", "registered model's own graph"),
    ],
)
async def test_what_is_refused(author, sql, says):
    with pytest.raises(NotAvailableHere, match=says):
        await author(sql)
    assert await author.kept() == []


async def test_drop_if_exists_of_none_is_no_error(author):
    await author("DROP PROPERTY GRAPH IF EXISTS sales.none")


# ---- who may ------------------------------------------------------------------------------------


async def test_without_the_right_a_graph_is_asked_for_and_carried_out_on_approval(
    author,
    engine,  # noqa: F811
):
    with pytest.raises(ApiError) as refused:
        await author(GRAPH, capabilities=("full_results",))
    assert refused.value.status_code == 403
    assert await author.kept() == []
    [(kind, right, payload)] = await author.asked()
    assert (kind, right, payload["name"]) == ("property_graph", "approve_view", "sales.g")
    author.acting(capabilities=("approve_view",))
    await author.rebuilt()
    done = await property_graphs.carry_out(SimpleNamespace(context={}), payload)
    assert done.success
    assert (await _answer(engine, READ))[1] == [("Ada",), ("Bo",), ("Cy",)]


async def test_a_table_the_author_is_not_served_is_as_one_that_is_not_there(author):
    said = []
    for table in ("hr.people", "hr.nothing"):
        with pytest.raises(NotAvailableHere) as refused:
            await author(
                f"CREATE PROPERTY GRAPH sales.g VERTEX TABLES ({table})", domain_access=("sales",)
            )
        said.append(str(refused.value).replace(table, "?"))
    assert said[0] == said[1]
    assert await author.asked() == []


@pytest.mark.parametrize(
    "said", ["PROPERTIES (salary)", "PROPERTIES (salary + 1 AS more)", "PROPERTIES (none_such)"]
)
async def test_a_column_the_author_is_not_served_is_as_one_that_is_not_there(author, said):
    with pytest.raises(NotAvailableHere, match="has no column"):
        await author(
            f"CREATE PROPERTY GRAPH hr.g VERTEX TABLES (hr.people {said})",
            hidden={PEOPLE: {"salary"}},
        )


async def test_all_columns_are_those_the_author_is_served(author):
    await author(
        "CREATE PROPERTY GRAPH hr.g VERTEX TABLES (hr.people)", hidden={PEOPLE: {"salary"}}
    )
    async with author.db.acquire() as conn:
        assert "salary" not in (await graph_repo.get(conn, "hr.g"))["definition"]


async def test_a_graph_in_a_domain_that_is_not_the_authors_is_asked_for(author):
    with pytest.raises(ApiError):
        await author(GRAPH.replace("sales.g", "hr.g"), domain_access=("sales",))
    assert [(k, p["domain_id"]) for k, _r, p in await author.asked()] == [("property_graph", "hr")]


async def test_a_graph_is_dropped_by_who_may_author_one(author):
    await author(GRAPH)
    with pytest.raises(ApiError) as refused:
        await author("DROP PROPERTY GRAPH sales.g", capabilities=("full_results",))
    assert refused.value.status_code == 403
    with pytest.raises(NotAvailableHere, match="no property graph"):
        await author("DROP PROPERTY GRAPH sales.g", domain_access=("hr",))
    assert await author.kept() == ["sales.g"]


# ---- an edge that is no registered relationship -------------------------------------------------


async def _joined(db) -> set[tuple]:
    async with db.acquire() as conn:
        found = await conn.execute_core(
            select(
                relationships.c.source_table_id,
                relationships.c.source_column,
                relationships.c.target_table_id,
                relationships.c.target_column,
            )
        )
        return {tuple(r) for r in found.fetchall()}


async def test_who_may_make_a_relationship_has_it_made_with_the_graph(author):
    before = await _joined(author.db)
    await author(UNREGISTERED)
    assert await _joined(author.db) - before == {(2, "price", CUSTOMERS, "id")}
    assert await author.kept() == ["sales.n"]


async def test_two_joins_to_one_table_are_two_fields_of_it(author):
    await author(
        "CREATE PROPERTY GRAPH sales.n VERTEX TABLES (sales.customers) EDGE TABLES (sales.orders "
        "SOURCE KEY (total) REFERENCES customers (id) DESTINATION KEY (id) REFERENCES customers "
        "(id) NO PROPERTIES)"
    )
    async with author.db.acquire() as conn:
        found = await conn.execute_core(
            select(relationships.c.source_column, relationships.c.graphql_alias).where(
                relationships.c.id.startswith("graph_")
            )
        )
        fields = {tuple(r) for r in found.fetchall()}
    assert fields == {("total", "customersByTotal"), ("id", "customersById")}


async def test_for_anyone_else_it_is_asked_for_with_the_graph_which_waits_for_it(author):
    before = await _joined(author.db)
    with pytest.raises(ApiError):
        await author(UNREGISTERED, capabilities=("create_view",))
    assert await _joined(author.db) == before
    asked = await author.asked()
    assert [kind for kind, _right, _payload in asked] == ["relationship", "property_graph"]
    early = await property_graphs.carry_out(SimpleNamespace(context={}), asked[1][2])
    assert (early.success, early.code) == (False, "schema.view_relationships_unapproved")
    assert await author.kept() == []


async def test_a_graph_that_is_refused_leaves_no_relationship(author):
    await author(UNREGISTERED.replace("sales.n", "sales.g"))
    before = await _joined(author.db)
    again = UNREGISTERED.replace("sales.n", "sales.g").replace("(price)", "(id)")
    with pytest.raises(NotAvailableHere, match="already"):
        await author(again)
    assert await _joined(author.db) == before


# ---- the tables beneath it ------------------------------------------------------------------------


async def test_a_table_a_graph_names_is_held_by_it(author):
    await author(GRAPH)
    async with author.db.acquire() as conn:
        held = await integrity.guard(conn, integrity.ObjectRef("table", CUSTOMERS))
        free = await integrity.guard(conn, integrity.ObjectRef("table", PEOPLE))
    assert integrity.ObjectRef("property_graph", "sales.g") in {d.ref for d in held}
    assert integrity.ObjectRef("property_graph", "sales.g") not in {d.ref for d in free}


@pytest.mark.parametrize(
    ("column", "named"), [("cust_no", True), ("total", True), ("note", False), ("region", False)]
)
async def test_a_column_a_graph_names_is_held_by_it(author, column, named):
    await author(GRAPH)
    table = {"note": 4, "region": 4}.get(column, model.ORDERS)
    async with author.db.acquire() as conn:
        held = await integrity.column_dependents(conn, table, column)
    assert (integrity.ObjectRef("property_graph", "sales.g") in {d.ref for d in held}) is named


async def test_a_graph_whose_table_is_gone_is_refused_saying_so(author, engine):  # noqa: F811
    await author(GRAPH)
    st = app_mod.state
    left = {k: t for k, t in st.view_context.tables.items() if t.table_id != CUSTOMERS}
    st.property_graphs = DeclaredGraphs(
        st.property_graphs.graphs, replace(st.view_context, tables=left), st.tables
    )
    with pytest.raises(NotAvailableHere, match="no longer in the model"):
        await _answer(engine, READ)


async def test_no_table_takes_the_model_graphs_name():
    from provisa.core import domain_policy

    for name, alias in (("provisa_graph", None), ("Provisa_Graph", None), ("t", "provisa_graph")):
        with pytest.raises(domain_policy.ReservedGraphName):
            domain_policy.require_table_name(name, alias)
