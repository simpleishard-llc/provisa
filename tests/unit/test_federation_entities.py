# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f3e52-6d0e-4c49-9a83-f8a7e1d2c4b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-259: the subgraph's _service and _entities (provisa/api/data/federation.py).

_entities is rewritten into an ordinary query of the declared role's own schema, so it is read
through the governed pipeline as that role; these tests hold the rewrite and the answer's shape.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from graphql import (
    GraphQLArgument,
    GraphQLField,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLString,
    parse,
    print_ast,
)

from provisa.api.data import federation as fed_mod
from provisa.api.errors import ApiError
from provisa.core.models import FederationConfig


def _comparison(name: str, scalar) -> GraphQLInputObjectType:
    return GraphQLInputObjectType(
        name,
        {
            "eq": GraphQLInputField(scalar),
            "in": GraphQLInputField(GraphQLList(GraphQLNonNull(scalar))),
        },
    )


_INT = _comparison("IntComparison", GraphQLInt)
_STR = _comparison("StringComparison", GraphQLString)


def _where(name: str, columns: dict) -> GraphQLInputObjectType:
    where: GraphQLInputObjectType = GraphQLInputObjectType(
        name,
        lambda: {
            **{c: GraphQLInputField(t) for c, t in columns.items()},
            "_or": GraphQLInputField(GraphQLList(GraphQLNonNull(where))),
        },
    )
    return where


def _surface():
    orders = GraphQLObjectType(
        "Orders",
        {
            "id": GraphQLField(GraphQLInt),
            "region": GraphQLField(GraphQLString),
            "amount": GraphQLField(GraphQLInt),
        },
    )
    customers = GraphQLObjectType(
        "Customers", {"id": GraphQLField(GraphQLInt), "name": GraphQLField(GraphQLString)}
    )
    shipments = GraphQLObjectType(
        "Shipments", {"region": GraphQLField(GraphQLString), "seq": GraphQLField(GraphQLInt)}
    )
    notes = GraphQLObjectType("Notes", {"body": GraphQLField(GraphQLString)})

    def root(gql_type, where):
        return GraphQLField(
            GraphQLList(GraphQLNonNull(gql_type)),
            args={"where": GraphQLArgument(where), "limit": GraphQLArgument(GraphQLInt)},
        )

    query = GraphQLObjectType(
        "Query",
        {
            "orders": root(
                orders,
                _where("OrdersWhere", {"id": _INT, "region": _STR, "amount": _INT}),
            ),
            "customers": root(customers, _where("CustomersWhere", {"id": _INT, "name": _STR})),
            "shipments": root(shipments, _where("ShipmentsWhere", {"region": _STR, "seq": _INT})),
            "notes": root(notes, _where("NotesWhere", {"body": _STR})),
        },
    )
    meta = {
        "orders": SimpleNamespace(table_id=1, field_name="orders", type_name="Orders"),
        "customers": SimpleNamespace(table_id=2, field_name="customers", type_name="Customers"),
        "shipments": SimpleNamespace(table_id=3, field_name="shipments", type_name="Shipments"),
        "notes": SimpleNamespace(table_id=4, field_name="notes", type_name="Notes"),
    }
    ctx = SimpleNamespace(
        tables=meta,
        # Notes has a designated key the role cannot see (its column is not in the type);
        # nothing else is designated beyond these.
        pk_columns={1: ["id"], 2: ["id"], 3: ["region", "seq"], 4: ["note_id"]},
        physical_to_gql={
            (1, "id"): "id",
            (2, "id"): "id",
            (3, "region"): "region",
            (3, "seq"): "seq",
        },
    )
    return SimpleNamespace(schema=GraphQLSchema(query=query), context=ctx)


@pytest.fixture
def fed():
    return fed_mod.federated(_surface(), "org-a", "partner")


def _read(fed, query: str, variables: dict | None = None):
    own = fed_mod.reader(fed.surface, "org-a", "partner")
    return fed_mod.federation_read(parse(query), variables, fed, own)


ENTITIES = """
query ($representations: [_Any!]!) {
  _entities(representations: $representations) {
    __typename
    ... on Orders { amount }
    ... on Customers { name }
  }
}
"""


class TestEntityTypes:
    def test_designated_keys_the_role_sees(self, fed):
        assert {n: t.keys for n, t in fed.types.items()} == {
            "Orders": ("id",),
            "Customers": ("id",),
            "Shipments": ("region", "seq"),
        }

    def test_key_the_role_cannot_see_is_no_entity(self, fed):
        assert "Notes" not in fed.types

    def test_sdl_keys_each_entity(self, fed):
        assert 'type Orders @key(fields: "id")' in fed.sdl
        assert 'type Shipments @key(fields: "region seq")' in fed.sdl
        assert "type Notes @key" not in fed.sdl

    def test_schema_offers_service_and_entities(self, fed):
        assert {"_service", "_entities"} <= set(fed.schema.query_type.fields)


class TestFederatedCache:
    def test_same_surface_reuses(self):
        surface = _surface()
        assert fed_mod.federated(surface, "o", "r") is fed_mod.federated(surface, "o", "r")

    def test_new_surface_rebuilds(self):
        first = fed_mod.federated(_surface(), "o", "r")
        assert fed_mod.federated(_surface(), "o", "r") is not first


class TestService:
    def test_service_answers_sdl(self, fed):
        read = _read(fed, "query __ApolloGetServiceDefinition__ { _service { sdl } }")
        assert isinstance(read, fed_mod.ServiceRead)
        assert read.answer(fed.sdl) == {"data": {"_service": {"sdl": fed.sdl}}}

    def test_plain_query_is_no_federation_read(self, fed):
        assert _read(fed, "{ orders { id } }") is None

    def test_federation_field_is_asked_alone(self, fed):
        with pytest.raises(ApiError) as exc:
            _read(fed, "{ _service { sdl } orders { id } }")
        assert exc.value.code == "data.federation_field_alone"


class TestEntitiesRewrite:
    def test_one_governed_read_per_type(self, fed):
        reps = [
            {"__typename": "Orders", "id": 1},
            {"__typename": "Customers", "id": 10},
            {"__typename": "Orders", "id": 2},
            {"__typename": "Orders", "id": 1},
        ]
        read = _read(fed, ENTITIES, {"representations": reps})
        assert isinstance(read, fed_mod.EntitiesRead)
        printed = print_ast(read.document)
        assert "e0: orders(where: {id: {in: $e0_id}}, limit: 2)" in printed
        assert "e1: customers(where: {id: {in: $e1_id}}, limit: 1)" in printed
        assert "_entities" not in printed
        assert read.variables == {"e0_id": [1, 2], "e1_id": [10]}

    def test_reads_what_the_router_asked_and_the_key(self, fed):
        reps = [{"__typename": "Orders", "id": 1}]
        printed = print_ast(_read(fed, ENTITIES, {"representations": reps}).document)
        assert "amount" in printed and "id" in printed
        assert "name" not in printed  # Customers' selection: no Customers asked for

    def test_named_fragment(self, fed):
        query = """
        query ($r: [_Any!]!) { _entities(representations: $r) { ...O } }
        fragment O on Orders { region }
        """
        read = _read(fed, query, {"r": [{"__typename": "Orders", "id": 3}]})
        assert "region" in print_ast(read.document)

    def test_composite_key_is_an_or_of_its_columns(self, fed):
        reps = [
            {"__typename": "Shipments", "region": "us", "seq": 1},
            {"__typename": "Shipments", "region": "eu", "seq": 2},
        ]
        query = (
            "query ($r: [_Any!]!) { _entities(representations: $r) { ... on Shipments { seq } } }"
        )
        read = _read(fed, query, {"r": reps})
        printed = print_ast(read.document)
        assert "_or: [{region: {eq: $e0_0_region}, seq: {eq: $e0_0_seq}}" in printed
        assert read.variables["e0_1_region"] == "eu"

    def test_unknown_type_refused(self, fed):
        with pytest.raises(ApiError) as exc:
            _read(fed, ENTITIES, {"representations": [{"__typename": "Notes", "note_id": 1}]})
        assert exc.value.code == "data.entity_type_unknown"

    def test_missing_key_refused(self, fed):
        with pytest.raises(ApiError) as exc:
            _read(fed, ENTITIES, {"representations": [{"__typename": "Orders"}]})
        assert exc.value.code == "data.entity_key_missing"


class TestEntitiesAnswer:
    def test_in_order_with_typename_and_null_for_unseen_rows(self, fed):
        reps = [
            {"__typename": "Orders", "id": 1},
            {"__typename": "Customers", "id": 10},
            {"__typename": "Orders", "id": 2},
        ]
        read = _read(fed, ENTITIES, {"representations": reps})
        # The role's row rules hid order 2: the governed read has no row for it.
        body = {"data": {"e0": [{"id": 1, "amount": 5}], "e1": [{"id": 10, "name": "Ada"}]}}
        assert read.answer(body) == {
            "data": {
                "_entities": [
                    {"__typename": "Orders", "id": 1, "amount": 5},
                    {"__typename": "Customers", "id": 10, "name": "Ada"},
                    None,
                ]
            }
        }

    def test_redirected_answer_refused(self, fed):
        read = _read(fed, ENTITIES, {"representations": [{"__typename": "Orders", "id": 1}]})
        with pytest.raises(ApiError) as exc:
            read.answer({"data": {"e0": None}, "redirect": {"redirect_url": "x"}})
        assert exc.value.status_code == 413


class TestSubgraph:
    def test_org_override_replaces_the_file(self):
        state = SimpleNamespace(
            settings_overrides={"federation": {"enabled": True, "sdl_role": "partner"}},
            config=SimpleNamespace(federation=FederationConfig()),
        )
        assert fed_mod.subgraph(state).sdl_role == "partner"

    def test_file_when_no_override(self):
        cfg = FederationConfig(subgraph_name="s")
        state = SimpleNamespace(settings_overrides={}, config=SimpleNamespace(federation=cfg))
        assert fed_mod.subgraph(state) is cfg

    def test_no_config_serves_no_subgraph(self):
        state = SimpleNamespace(settings_overrides={}, config=None)
        assert fed_mod.subgraph(state).enabled is False


# --- each request as its caller ---------------------------------------------------------------


def _root(gql_type, where):
    return GraphQLField(
        GraphQLList(GraphQLNonNull(gql_type)),
        args={"where": GraphQLArgument(where), "limit": GraphQLArgument(GraphQLInt)},
    )


def _role_surface(tables: dict[str, dict], keyless: tuple[str, ...] = ()):
    """A role's surface of ``tables`` (type name -> its fields), each keyed by ``id``; a field
    whose value names another type is a relationship to it."""
    types: dict = {}

    def fields(columns):
        return lambda: {
            c: GraphQLField(types[t] if isinstance(t, str) else t) for c, t in columns.items()
        }

    for name, columns in tables.items():
        types[name] = GraphQLObjectType(name, fields(columns))
    comparisons = {GraphQLInt: _INT, GraphQLString: _STR}
    roots, metas, keys, names = {}, {}, {}, {}
    for i, (name, columns) in enumerate(tables.items()):
        scalars = {c: comparisons[t] for c, t in columns.items() if not isinstance(t, str)}
        roots[name.lower()] = _root(types[name], _where(f"{name}Where", scalars))
        metas[name.lower()] = SimpleNamespace(
            table_id=i, field_name=name.lower(), type_name=name, table_name=name.lower()
        )
        keys[i] = ["id"]
        if name not in keyless:
            names[(i, "id")] = "id"
    context = SimpleNamespace(
        tables=metas,
        pk_columns=keys,
        physical_to_gql=names,
        left_out_fields={},
        missing_capability={},
        listed_only={},
        role_id="r",
    )
    return SimpleNamespace(
        schema=GraphQLSchema(query=GraphQLObjectType("Query", roots)), context=context
    )


_PUBLISHED = {
    "Orders": {
        "id": GraphQLInt,
        "region": GraphQLString,
        "note": GraphQLString,
        "customer": "Customers",
    },
    "Customers": {"id": GraphQLInt, "name": GraphQLString, "email": GraphQLString},
    "Payouts": {"id": GraphQLInt, "total": GraphQLInt},
}
_CALLER = {
    "Orders": {"id": GraphQLInt, "region": GraphQLString, "customer": "Customers"},
    "Customers": {"id": GraphQLInt, "name": GraphQLString},
}


def _routed(query: str, variables=None, *, caller=None, enabled=True, published=_PUBLISHED):
    surfaces = {"publisher": _role_surface(published)} if published else {}
    block = {"enabled": enabled, "sdl_role": "publisher"}
    state = SimpleNamespace(
        settings_overrides={"federation": block}, surfaces=surfaces, active_org_id="org-a"
    )
    own = caller or _role_surface(_CALLER)
    found = fed_mod.routed_read(state, own, "caller", query, variables)
    return None if found is None else found[1]


_ENTITY_READ = "query ($r: [_Any!]!) {{ _entities(representations: $r) {{ {} }} }}"


class TestEntitiesAsTheCaller:
    def test_unseen_field_is_not_read_and_is_null(self):
        query = _ENTITY_READ.format("... on Orders { region note }")
        read = _routed(query, {"r": [{"__typename": "Orders", "id": 1}]})
        assert "note" not in print_ast(read.document)
        body = {"data": {"e0": [{"id": 1, "region": "us"}]}}
        assert read.answer(body)["data"]["_entities"] == [
            {"__typename": "Orders", "id": 1, "region": "us", "note": None}
        ]

    def test_only_unseen_fields_still_answers_the_row(self):
        query = _ENTITY_READ.format("... on Orders { note }")
        read = _routed(query, {"r": [{"__typename": "Orders", "id": 1}]})
        assert read.answer({"data": {"e0": [{"id": 1}]}})["data"]["_entities"] == [
            {"__typename": "Orders", "id": 1, "note": None}
        ]

    def test_unseen_type_is_null_and_the_others_are_read(self):
        query = _ENTITY_READ.format("... on Payouts { total } ... on Orders { region }")
        reps = [{"__typename": "Payouts", "id": 7}, {"__typename": "Orders", "id": 1}]
        read = _routed(query, {"r": reps})
        assert "payouts" not in print_ast(read.document)
        found = read.answer({"data": {"e0": [{"id": 1, "region": "us"}]}})["data"]["_entities"]
        assert found[0] is None
        assert found[1]["region"] == "us"

    def test_nothing_seen_reads_nothing(self):
        query = _ENTITY_READ.format("... on Payouts { total }")
        read = _routed(query, {"r": [{"__typename": "Payouts", "id": 7}]})
        assert read.document is None
        assert read.answer({"data": {}}) == {"data": {"_entities": [None]}}

    def test_unseen_key_is_no_row(self):
        caller = _role_surface({"Orders": {"region": GraphQLString}}, keyless=("Orders",))
        query = _ENTITY_READ.format("... on Orders { region }")
        read = _routed(query, {"r": [{"__typename": "Orders", "id": 1}]}, caller=caller)
        assert read.document is None
        assert read.answer({"data": {}}) == {"data": {"_entities": [None]}}

    def test_a_type_nobody_publishes_is_refused(self):
        caller = _role_surface({**_CALLER, "Secrets": {"id": GraphQLInt}})
        query = _ENTITY_READ.format("... on Orders { region }")
        with pytest.raises(ApiError) as exc:
            _routed(query, {"r": [{"__typename": "Secrets", "id": 1}]}, caller=caller)
        assert exc.value.code == "data.entity_type_unknown"


class TestRootFieldsAsTheCaller:
    def test_unseen_fields_at_every_depth_are_null(self):
        read = _routed("{ o: orders { id n: note customer { name email } } }")
        printed = print_ast(read.document)
        assert "note" not in printed and "email" not in printed
        rows = [{"id": 1, "customer": {"name": "Ada"}}, {"id": 2, "customer": None}]
        assert read.answer({"data": {"o": rows}, "extensions": {"x": 1}}) == {
            "data": {
                "o": [
                    {"id": 1, "customer": {"name": "Ada", "email": None}, "n": None},
                    {"id": 2, "customer": None, "n": None},
                ]
            },
            "extensions": {"x": 1},
        }

    def test_rows_with_nothing_seen_of_them_are_kept(self):
        read = _routed("{ orders { note } }")
        body = {"data": {"orders": [{"__typename": "Orders"}, {"__typename": "Orders"}]}}
        assert read.answer(body) == {"data": {"orders": [{"note": None}, {"note": None}]}}

    def test_unseen_table_is_null(self):
        read = _routed("{ payouts { total } orders { id } }")
        assert "payouts" not in print_ast(read.document)
        assert read.answer({"data": {"orders": []}}) == {"data": {"orders": [], "payouts": None}}
        nothing = _routed("{ payouts { total } }")
        assert nothing.document is None
        assert nothing.answer({"data": {}}) == {"data": {"payouts": None}}

    def test_fragments_are_expanded_and_decided(self):
        read = _routed(
            """query ($no: Boolean = false, $region: String) {
                 orders(where: {region: {eq: $region}}) { ...O region @include(if: $no) }
               }
               fragment O on Orders { id note ... on Orders { customer { email name } } }""",
            {"region": "us"},
        )
        printed = print_ast(read.document)
        assert "fragment" not in printed and "@include" not in printed
        assert printed.count("region") == 3  # the variable's declaration, the condition, its use
        assert read.variables == {"region": "us"}
        assert read.hidden.within["orders"].keys == ["note"]

    @pytest.mark.parametrize(
        "query",
        [
            '{ orders(where: {note: {eq: "x"}}) { id note } }',
            '{ orders(where: {_or: [{note: {eq: "x"}}]}) { note } }',
        ],
    )
    def test_condition_on_an_unseen_field_is_refused(self, query):
        assert _routed(query) is None

    def test_redirected_answer_refused(self):
        with pytest.raises(ApiError) as exc:
            _routed("{ orders { id note } }").answer({"data": {"orders": None}, "redirect": {}})
        assert exc.value.status_code == 413


class TestWhatIsNoRoutersRead:
    def test_field_the_subgraph_does_not_publish(self):
        assert _routed("{ orders { id nonesuch } }") is None

    def test_service_is_the_declared_roles_alone(self):
        assert _routed("{ _service { sdl } }") is None

    def test_no_subgraph_served(self):
        assert _routed("{ orders { id note } }", enabled=False) is None

    def test_declared_role_removed_since(self):
        assert _routed("{ orders { id note } }", published=None) is None

    def test_mutation_is_never_read_by_the_published_schema(self, monkeypatch):
        # What refuses a mutation names the role whose schema refused it: not the caller's to read.
        monkeypatch.setattr(fed_mod, "parse_query", lambda *a, **k: pytest.fail("asked"))
        assert _routed("mutation { insert_payouts(object: {total: 1}) { id } }") is None

    def test_introspection_beside_data(self):
        assert _routed("{ __typename orders { note } }") is None

    def test_several_operations(self):
        assert _routed("query A { orders { note } } query B { orders { id } }") is None
