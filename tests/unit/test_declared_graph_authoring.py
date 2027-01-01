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

import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select

import provisa.api.app as app_mod
from provisa.api import property_graphs
from provisa.api.admin import read_rights
from provisa.api.errors import ApiError
from provisa.compiler.definitions import NotAvailableHere
from provisa.core import env_merge
from provisa.core.env_deploy import DeployError, deploy_tree
from provisa.core.env_project import project
from provisa.core.environments import org_schema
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
from tests.unit.test_library_tags_stay_with_their_environment import (  # noqa: F401 -- a fixture
    DEV,
    ORG,
    envs,
)

#: The second role of a caller who acts as two.
ALSO = "also"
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
        acts_as = [role, *([ALSO] if ALSO in state.roles else [])]
        identity = SimpleNamespace(user_id="ada", roles=acts_as, acting_roles=acts_as)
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

    def acting(also=None, **rights):
        """``also``: the capabilities and domains of a second role the caller acts as."""
        rights.setdefault("capabilities", AUTHOR)
        st = model.state(**rights)
        st.model_db = db
        if also is not None:
            capabilities, reached = also
            st.roles[ALSO] = {
                "id": ALSO,
                "capabilities": list(capabilities),
                "domain_access": list(reached),
                "own_domain_access": list(reached),
            }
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
    call.request_of = request_of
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


async def test_who_reaches_every_domain_is_told_there_is_none_of_the_name(author):
    with pytest.raises(NotAvailableHere, match="there is no domain nowhere"):
        await author(GRAPH.replace("sales.g", "nowhere.g"), domain_access=("*",))
    assert await author.kept() == []
    assert await author.asked() == []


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


@pytest.mark.parametrize(
    "definition",
    [GRAPH, GRAPH.replace("(id) REF", "(none_such) REF")],
    ids=["whole", "naming no column"],
)
@pytest.mark.parametrize("rights", [AUTHOR, ("full_results",)], ids=["author", "reader"])
async def test_a_domain_is_named_to_its_author_as_it_was_written(author, definition, rights):
    """One outside the author's domains is answered, and kept in the request, as the name given."""
    async with author.db.acquire() as conn:
        for domain in ("Field-Ops", "closed"):
            await conn.execute_core(insert(domains).values(id=domain, retired=domain == "closed"))
    said = []
    for domain in ("hr", "field_ops", "closed", "nowhere"):
        before = len(await author.asked())
        with pytest.raises((ApiError, NotAvailableHere)) as refused:
            await author(
                definition.replace("sales.g", f"{domain}.g"),
                domain_access=("sales",),
                capabilities=rights,
            )
        kept = [(k, r, sorted(p.items())) for k, r, p in (await author.asked())[before:]]
        answer = (type(refused.value), str(refused.value), kept)
        said.append(re.sub(r"#\d+", "#N", repr(answer)).replace(domain, "?"))
    assert len(set(said)) == 1, said
    assert await author.kept() == []


async def test_a_request_is_carried_out_in_the_domain_it_names(author):
    async with author.db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="Field-Ops"))
    for domain in ("field_ops", "nowhere"):
        with pytest.raises(ApiError):
            await author(GRAPH.replace("sales.g", f"{domain}.g"), domain_access=("sales",))
    found, absent = [payload for _kind, _right, payload in await author.asked()]
    author.acting(capabilities=("approve_view",))
    await author.rebuilt()
    done = await property_graphs.carry_out(SimpleNamespace(context={}), found)
    assert done.success
    async with author.db.acquire() as conn:
        [held] = await graph_repo.list_all(conn)
    assert (held["name"], held["domain_id"]) == ("Field_Ops.g", "Field-Ops")
    with pytest.raises(NotAvailableHere, match="there is no domain nowhere"):
        await property_graphs.carry_out(SimpleNamespace(context={}), absent)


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
    assert fields == {("total", "salesCustomersIdByTotal"), ("id", "salesCustomersIdById")}


async def test_the_model_is_built_with_every_relationship_graphs_make(author, monkeypatch):
    """One column joined to two tables of one name, and to two columns of one table, is as many
    relationships, each a field of its own: two of one field fail the whole model's build."""
    for name, to, column in (
        ("a", "sales.customers", "id"),
        ("b", "crm.customers", "id"),
        ("c", "hr.people", "manager_id"),
        ("d", "hr.people", "salary"),
    ):
        await author(
            f"CREATE PROPERTY GRAPH sales.{name} VERTEX TABLES (sales.orders, {to} AS v) EDGE "
            "TABLES (sales.orders AS e SOURCE KEY (id) REFERENCES orders (id) DESTINATION KEY "
            f"(total) REFERENCES v ({column}) NO PROPERTIES)"
        )
    async with author.db.acquire() as conn:
        found = await conn.execute_core(
            select(relationships).where(relationships.c.id.startswith("graph_"))
        )
        made = [
            {**model._relationship(r["id"], 0, "", 0, ""), **{k: v for k, v in r.items() if v}}
            for r in (dict(row._mapping) for row in found.fetchall())
        ]
    assert len(made) == 4
    model.state(relationships=[*model.RELATIONSHIPS, *made])


async def test_a_field_another_relationship_has_is_refused_before_anything_is_kept(author):
    async with author.db.acquire() as conn:
        await conn.execute_core(
            relationships.update()
            .where(relationships.c.id == "placed_by")
            .values(graphql_alias="salesCustomersIdByTotal")
        )
    with pytest.raises(NotAvailableHere, match="the relationship placed_by"):
        await author(
            "CREATE PROPERTY GRAPH sales.n VERTEX TABLES (sales.orders, sales.customers) EDGE "
            "TABLES (sales.orders AS e SOURCE KEY (id) REFERENCES orders (id) DESTINATION KEY "
            "(total) REFERENCES customers (id) NO PROPERTIES)"
        )
    assert await author.kept() == []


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


@pytest.mark.parametrize(
    ("also", "made"),
    [
        ((("create_relationship",), ("hr",)), False),
        ((("create_relationship",), ("sales",)), True),
        ((("create_relationship",), ("*",)), True),
    ],
)
async def test_the_right_to_relate_is_asked_in_the_source_tables_domain(author, also, made):
    before = await _joined(author.db)
    rights = {"capabilities": ("create_view", "full_results"), "domain_access": ("sales",)}
    if made:
        await author(UNREGISTERED, also=also, **rights)
        assert await _joined(author.db) - before == {(2, "price", CUSTOMERS, "id")}
        return
    with pytest.raises(ApiError) as refused:
        await author(UNREGISTERED, also=also, **rights)
    assert refused.value.status_code == 403
    assert await _joined(author.db) == before
    assert await author.kept() == []
    assert [kind for kind, _r, _p in await author.asked()] == ["relationship", "property_graph"]


async def test_each_relationship_is_asked_in_its_own_domain(author):
    """One join of two outside the right: neither is made, and both are asked for."""
    before = await _joined(author.db)
    with pytest.raises(ApiError):
        await author(
            "CREATE PROPERTY GRAPH sales.n VERTEX TABLES (sales.customers, hr.people) EDGE TABLES "
            "(sales.orders AS a SOURCE KEY (total) REFERENCES customers (id) DESTINATION KEY (total) "
            "REFERENCES customers (id) NO PROPERTIES, hr.people AS b SOURCE KEY (salary) REFERENCES "
            "people (id) DESTINATION KEY (salary) REFERENCES people (id) NO PROPERTIES)",
            capabilities=("create_view", "full_results"),
            also=(("create_relationship",), ("sales",)),
        )
    assert await _joined(author.db) == before
    asked = [kind for kind, _right, _payload in await author.asked()]
    assert asked == ["relationship", "relationship", "property_graph"]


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


@pytest.mark.parametrize(("reached", "told"), [(("sales",), False), (("sales", "hr"), True)])
async def test_a_dependent_graph_is_named_to_who_reaches_its_domain(author, reached, told):
    await author(GRAPH.replace("sales.g", "hr.plan"))
    st = author.acting(capabilities=("table_registration",), domain_access=reached)
    for table in st.tables:
        table.setdefault("computed_columns", [])
    reader = read_rights.reader_for_request(await author.request_of(st, ROLE))
    async with author.db.acquire() as conn:
        beneath = await integrity.guard(conn, integrity.ObjectRef("table", CUSTOMERS))
        named = await read_rights.readable_dependents(conn, reader, beneath)
        on_column = await integrity.column_dependents(conn, model.ORDERS, "total")
        report = await read_rights.readable_columns_report(conn, reader, {"total": on_column})
    graph = integrity.ObjectRef("property_graph", "hr.plan")
    assert graph in {d.ref for d in beneath}
    assert graph in {d.ref for d in on_column}
    assert (graph in {d.ref for d in named}) is told
    assert ("hr.plan" in read_rights.referred_text("held by", named)) is told
    assert ("hr.plan" in read_rights.column_drop_text("orders", report)) is told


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


# ---- carried between environments ---------------------------------------------------------------------


async def _graphs(db) -> dict[str, str]:
    async with db.acquire() as conn:
        return {g["name"]: g["definition"] for g in await graph_repo.list_all(conn)}


@pytest.fixture
async def graph_in_prod(envs):  # noqa: F811
    """Two environments, prod holding the model and :data:`GRAPH` as it is kept."""
    prod, dev = envs
    st = model.state(graphs=(GRAPH,))
    (graph,) = st.property_graphs.graphs
    async with prod.acquire() as conn:
        await _fill(conn)
        assert await graph_repo.insert(conn, "sales.g", "sales", graph.tree.sql("postgres"))
    return prod, dev


async def _tree(prod) -> dict:
    async with prod.acquire() as conn:
        return await project(conn, org_schema(ORG))


async def test_a_graph_is_carried_by_a_deploy_a_merge_and_their_removals(graph_in_prod):
    prod, dev = graph_in_prod
    held = await _graphs(prod)
    await deploy_tree(prod, ORG, DEV, await _tree(prod), ref="test")
    assert await _graphs(dev) == held
    async with dev.acquire() as conn:
        assert await graph_repo.delete(conn, "sales.g")
    await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    assert await _graphs(dev) == held
    async with prod.acquire() as conn:
        assert await graph_repo.delete(conn, "sales.g")
    await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    assert await _graphs(dev) == {}


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("SELECT 1", "no CREATE PROPERTY GRAPH"),
        ("CREATE PROPERTY GRAPH sales.g VERTEX", "holds no property graph"),
        ("DROP PROPERTY GRAPH sales.g", "no CREATE PROPERTY GRAPH"),
        ("CREATE PROPERTY GRAPH hr.g VERTEX TABLES (hr.people)", "of the graph hr.g"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (hr.people)", "of the graph g"),
        ("CREATE PROPERTY GRAPH sales.provisa_graph VERTEX TABLES (hr.people)", "no other takes"),
        (GRAPH, "written in part"),
        (
            "CREATE PROPERTY GRAPH sales.g VERTEX TABLES (sales.orders AS o KEY (id) LABEL o "
            "PROPERTIES (pg_read_file('x') AS x))",
            "none of SQL's own",
        ),
        (
            "CREATE PROPERTY GRAPH sales.g VERTEX TABLES (sales.orders AS o KEY (id) LABEL o NO "
            "PROPERTIES) EDGE TABLES (sales.orders AS e KEY (id) SOURCE KEY (id) REFERENCES o (id) "
            "DESTINATION KEY (id) REFERENCES x (id) LABEL e NO PROPERTIES)",
            "none of its vertex tables",
        ),
    ],
)
async def test_a_tree_brings_no_definition_a_model_is_not_built_from(graph_in_prod, said, why):
    prod, dev = graph_in_prod
    tree = await _tree(prod)
    (path,) = [p for p in tree if p.startswith("property-graphs/")]
    tree[path] = {**tree[path], "definition": said}
    if "provisa_graph" in said:  # by a file of that name
        tree[path.replace("sales.g", "sales.provisa_graph")] = tree.pop(path)
    with pytest.raises(DeployError, match=why):
        await deploy_tree(prod, ORG, DEV, tree, ref="test")
    assert await _graphs(dev) == {}
