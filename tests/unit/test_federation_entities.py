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

import asyncio
import dataclasses
import gc
import itertools
import weakref
from types import SimpleNamespace

import pytest
from graphql import (
    GraphQLArgument,
    GraphQLBoolean,
    GraphQLField,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLFloat,
    GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLString,
    parse,
    print_ast,
    validate,
)

from provisa.api.data import federation as fed_mod
from provisa.api.data.graphql_http import GraphQLDocumentError
from provisa.api.errors import ApiError
from provisa.api.role_surface import LazySurface, RoleSurface
from provisa.compiler.in_clear import InClear
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads, RLSContext
from provisa.core.models import FederationConfig
from provisa.security.masking import MaskingRule, MaskType


def _comparison(name: str, scalar) -> GraphQLInputObjectType:
    return GraphQLInputObjectType(
        name,
        {
            "eq": GraphQLInputField(scalar),
            "in": GraphQLInputField(GraphQLList(GraphQLNonNull(scalar))),
        },
    )


_INT = _comparison("IntComparison", GraphQLInt)
_FLOAT = _comparison("FloatComparison", GraphQLFloat)
_STR = _comparison("StringComparison", GraphQLString)
# As the product's: a boolean is compared by equality alone.
_BOOL = GraphQLInputObjectType("BooleanComparison", {"eq": GraphQLInputField(GraphQLBoolean)})


def _where(name: str, columns: dict) -> GraphQLInputObjectType:
    where: GraphQLInputObjectType = GraphQLInputObjectType(
        name,
        lambda: {
            **{c: GraphQLInputField(t) for c, t in columns.items()},
            "_or": GraphQLInputField(GraphQLList(GraphQLNonNull(where))),
        },
    )
    return where


def _surface(member_reads: dict | None = None):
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
        aggregate_columns={
            1: [("id", "integer"), ("region", "varchar"), ("amount", "integer")],
            2: [("id", "integer"), ("name", "varchar")],
            3: [("region", "varchar"), ("seq", "integer")],
            4: [("body", "varchar")],
        },
    )
    return RoleSurface(
        schema=GraphQLSchema(query=query),
        context=ctx,
        rls=RLSContext(rules={}, member_reads=member_reads or {}),
    )


@pytest.fixture
def fed():
    # Self-contained: another module imports it. The form lives as long as its surface does.
    surface = _surface()
    yield fed_mod.federated(surface, "org-a", "partner", surface.schema)


def _read(
    fed,
    query: str,
    variables: dict | None = None,
    masks: dict | None = None,
    member_reads: dict | None = None,
):
    state = SimpleNamespace(masking_rules=masks or {}, view_sql_map={})
    surface = _surface(member_reads)
    own = fed_mod.reader(state, surface, "partner", surface.schema)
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
        made = fed_mod.federated(surface, "o", "r", surface.schema)
        assert fed_mod.federated(surface, "o", "r", surface.schema) is made

    def test_new_surface_rebuilds(self):
        old, new = _surface(), _surface()
        first = fed_mod.federated(old, "o", "r", old.schema)
        assert fed_mod.federated(new, "o", "r", new.schema) is not first

    def test_a_surface_the_runtime_dropped_is_freed_with_its_form(self):
        surface = _surface()
        fed_mod.federated(surface, "o", "dropped", surface.schema)
        held = weakref.ref(surface)
        del surface
        gc.collect()
        assert held() is None
        assert ("o", "dropped") not in fed_mod._federated

    def test_dropping_the_old_surface_keeps_the_new_ones_form(self):
        old, new = _surface(), _surface()
        fed_mod.federated(old, "o", "rebuilt", old.schema)
        form = fed_mod.federated(new, "o", "rebuilt", new.schema)
        del old
        gc.collect()
        assert fed_mod.federated(new, "o", "rebuilt", new.schema) is form


class TestADeclaredRoleWithNoQueryFields:
    def test_is_refused_by_name(self):
        empty = RoleSurface(schema=GraphQLSchema(), context=_role_surface({}).context)
        with pytest.raises(ApiError) as exc:
            fed_mod.federated(empty, "org-a", "bare", empty.schema)
        assert exc.value.code == "data.subgraph_role_reads_nothing"
        assert "'bare'" in exc.value.detail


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
            {"__typename": "Shipments", "region": "us", "seq": 3},
            {"__typename": "Shipments", "region": "us", "seq": 1},
        ]
        query = (
            "query ($r: [_Any!]!) { _entities(representations: $r) { ... on Shipments { seq } } }"
        )
        read = _read(fed, query, {"r": reps})
        printed = print_ast(read.document)
        # The rows of one region are asked together, and each key once.
        assert "_or: [{region: {eq: $e0_0_region}, seq: {in: $e0_0_seq}}" in printed
        assert "limit: 3" in printed
        assert read.variables == {
            "e0_0_region": "us",
            "e0_0_seq": [1, 3],
            "e0_1_region": "eu",
            "e0_1_seq": [2],
        }

    def test_unknown_type_refused(self, fed):
        with pytest.raises(ApiError) as exc:
            _read(fed, ENTITIES, {"representations": [{"__typename": "Notes", "note_id": 1}]})
        assert exc.value.code == "data.entity_type_unknown"

    def test_missing_key_refused(self, fed):
        with pytest.raises(ApiError) as exc:
            _read(fed, ENTITIES, {"representations": [{"__typename": "Orders"}]})
        assert exc.value.code == "data.entity_key_missing"

    @pytest.mark.parametrize("variables", [{}, {"representations": None}])
    def test_no_representations_is_the_clients_error(self, fed, variables):
        with pytest.raises(GraphQLDocumentError) as exc:
            _read(fed, ENTITIES, variables)
        assert "representations" in exc.value.messages[0]

    def test_a_fragment_on_the_entity_union_is_read(self, fed):
        query = """query ($r: [_Any!]!) { _entities(representations: $r) {
                     ... on _Entity { ... on Orders { region } ... on Customers { name } } } }"""
        read = _read(fed, query, {"r": [{"__typename": "Orders", "id": 1}]})
        printed = print_ast(read.document)
        assert "region" in printed and "name" not in printed

    def test_a_skipped_fragment_is_not_read(self, fed):
        query = """query ($r: [_Any!]!) { _entities(representations: $r) {
                     ... on Orders @skip(if: true) { region } ... on Orders { amount } } }"""
        read = _read(fed, query, {"r": [{"__typename": "Orders", "id": 1}]})
        printed = print_ast(read.document)
        assert "amount" in printed and "region" not in printed

    @pytest.mark.parametrize(
        "query",
        [
            "query { ...Q } fragment Q on Query { _service { sdl } }",
            "query { ... { _service { sdl } } }",
            """query ($r: [_Any!]!) { ...Q }
               fragment Q on Query { _entities(representations: $r) { __typename } }""",
        ],
    )
    def test_a_federation_field_in_a_root_fragment_is_refused(self, fed, query):
        with pytest.raises(ApiError) as exc:
            _read(fed, query, {"r": [{"__typename": "Orders", "id": 1}]})
        assert exc.value.code == "data.federation_field_alone"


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

    def test_typename_under_an_alias(self, fed):
        query = _ENTITY_READ.format("t: __typename ... on Orders { amount u: __typename }")
        read = _read(fed, query, {"r": [{"__typename": "Orders", "id": 1}]})
        (found,) = read.answer({"data": {"e0": [{"id": 1, "amount": 5}]}})["data"]["_entities"]
        assert found == {"__typename": "Orders", "t": "Orders", "amount": 5, "u": "Orders", "id": 1}
        assert list(found)[1:4] == ["t", "amount", "u"]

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


def _related(gql_type, where):
    return GraphQLField(gql_type, args={"where": GraphQLArgument(where)})


def _role_surface(
    tables: dict[str, dict],
    keyless: tuple[str, ...] = (),
    member_reads: dict | None = None,
    key_type: str = "integer",
):
    """A role's surface of ``tables`` (type name -> its fields), each keyed by ``id``; a field
    whose value names another type is a relationship to it."""
    types: dict = {}
    wheres: dict = {}

    def fields(columns):
        return lambda: {
            c: _related(types[t], wheres[t]) if isinstance(t, str) else GraphQLField(t)
            for c, t in columns.items()
        }

    for name, columns in tables.items():
        types[name] = GraphQLObjectType(name, fields(columns))
    comparisons = {
        GraphQLInt: _INT,
        GraphQLFloat: _FLOAT,
        GraphQLString: _STR,
        GraphQLBoolean: _BOOL,
    }
    roots, metas, keys, names = {}, {}, {}, {}
    for i, (name, columns) in enumerate(tables.items()):
        scalars = {c: comparisons[t] for c, t in columns.items() if not isinstance(t, str)}
        wheres[name] = _where(f"{name}Where", scalars)
        roots[name.lower()] = _root(types[name], wheres[name])
        metas[name.lower()] = SimpleNamespace(
            table_id=i,
            field_name=name.lower(),
            type_name=name,
            table_name=name.lower(),
            original_table_name="",
            schema_name="public",
            source_id="s",
        )
        keys[i] = ["id"]
        if name not in keyless:
            names[(i, "id")] = "id"
    context = SimpleNamespace(
        tables=metas,
        pk_columns=keys,
        physical_to_gql=names,
        aggregate_columns={
            i: [(c, key_type if c == "id" else "varchar") for c in columns]
            for i, columns in enumerate(tables.values())
        },
        left_out_fields={},
        missing_capability={},
        listed_only={},
        role_id="r",
    )
    return RoleSurface(
        schema=GraphQLSchema(query=GraphQLObjectType("Query", roots)),
        context=context,
        rls=RLSContext(rules={}, member_reads=member_reads or {}),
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


def _routed(
    query: str,
    variables=None,
    *,
    caller=None,
    enabled=True,
    published=_PUBLISHED,
    masks=None,
    publisher=None,
    views=None,
    served=None,
):
    surfaces = {"publisher": publisher or _role_surface(published)} if published else {}
    block = {"enabled": enabled, "sdl_role": "publisher"}
    state = SimpleNamespace(
        settings_overrides={"federation": block},
        surfaces=surfaces,
        active_org_id="org-a",
        masking_rules=masks or {},
        view_sql_map=views or {},
    )
    own = caller or _role_surface(_CALLER)
    found = fed_mod.routed_read(state, own, "caller", served or own.schema, query, variables)
    return None if found is None else found[1]


_ENTITY_READ = "query ($r: [_Any!]!) {{ _entities(representations: $r) {{ {} }} }}"


class TestWhatTheCallerIsServedOfItsRole:
    """REQ-2478: a field the person is not served is none of theirs, though their role holds it."""

    _SERVED = {"Customers": {"id": GraphQLInt, "name": GraphQLString}}

    def test_a_root_field_it_is_not_served_is_null(self):
        served = _role_surface(self._SERVED).schema
        read = _routed("{ orders { id } customers { id } }", served=served)
        assert read is not None
        assert "orders" not in print_ast(read.document)

    def test_an_entity_it_is_not_served_is_null(self):
        served = _role_surface(self._SERVED).schema
        query = _ENTITY_READ.format("... on Orders { region } ... on Customers { name }")
        reps = [{"__typename": "Orders", "id": 1}, {"__typename": "Customers", "id": 1}]
        read = _routed(query, {"r": reps}, served=served)
        assert read is not None
        assert "orders" not in print_ast(read.document)

    def test_one_served_no_field_keeps_its_own_refusal(self):
        assert _routed("{ orders { id } }", served=GraphQLSchema()) is None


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


def _masked(role: str, rule: MaskingRule) -> dict:
    """``role`` reads Customers' key (table 1) under ``rule``."""
    return {(1, role): {"id": (rule, "integer")}}


_CONSTANT = MaskingRule(mask_type=MaskType.constant, value=None)


class TestAKeyTheCallerReadsMasked:
    QUERY = _ENTITY_READ.format("... on Orders { region } ... on Customers { name }")
    REPS = [{"__typename": "Customers", "id": 10}, {"__typename": "Orders", "id": 1}]

    def test_its_entities_are_null_and_the_rest_of_the_batch_is_read(self):
        read = _routed(self.QUERY, {"r": self.REPS}, masks=_masked("caller", _CONSTANT))
        assert "customers" not in print_ast(read.document)
        assert read.answer({"data": {"e0": [{"id": 1, "region": "us"}]}})["data"] == {
            "_entities": [None, {"__typename": "Orders", "id": 1, "region": "us"}]
        }

    def test_only_the_callers_own_masks_count(self):
        read = _routed(self.QUERY, {"r": self.REPS}, masks=_masked("publisher", _CONSTANT))
        assert "customers" in print_ast(read.document)

    def test_a_faked_key_is_read(self):
        fake = MaskingRule(mask_type=MaskType.fake)
        read = _routed(self.QUERY, {"r": self.REPS}, masks=_masked("caller", fake))
        assert "customers" in print_ast(read.document)

    def test_the_masks_are_those_of_the_model_the_surface_was_built_for(self):
        built_for = SimpleNamespace(masking_rules=_masked("caller", _CONSTANT), view_sql_map={})
        made = _role_surface(_CALLER)
        caller = dataclasses.replace(made, model=built_for)
        read = _routed(self.QUERY, {"r": self.REPS}, caller=caller)
        assert "customers" not in print_ast(read.document)

    def test_one_masked_column_of_a_composite_key(self, fed):
        query = _ENTITY_READ.format("... on Shipments { seq }")
        reps = [{"__typename": "Shipments", "region": "us", "seq": 1}]
        masks = {(3, "partner"): {"region": (_CONSTANT, "varchar")}}
        read = _read(fed, query, {"r": reps}, masks)
        assert read.document is None
        assert read.answer({"data": {}}) == {"data": {"_entities": [None]}}


_MASK = MaskingRule(mask_type=MaskType.constant, value="XX")
_EVERY_ROW, _US, _EU = "TRUE", "region = 'us'", "region = 'eu'"
_CLEAR = (PLAIN, None, "varchar")
_FIRST_MASK, _SECOND_MASK = (1, _MASK, "varchar"), (2, _CONSTANT, "varchar")
_UNSERVED = (HIDDEN, None, "varchar")


def _reads(column: str, *members) -> MemberReads:
    """``column`` as each member -- (row filter, treatment) -- reads it."""
    return MemberReads(
        flags=tuple(flag for flag, _ in members),
        columns={column: tuple(treatment for _, treatment in members)},
    )


class TestAKeyTheCallersRolesReadDifferently:
    """The caller acts as several roles: its key is judged by how each reads it (REQ-1620)."""

    QUERY = _ENTITY_READ.format("... on Orders { region } ... on Customers { name }")
    REPS = [{"__typename": "Customers", "id": 10}, {"__typename": "Orders", "id": 1}]

    @pytest.mark.parametrize(
        ("members", "clear"),
        [
            ([(_EVERY_ROW, _CLEAR), (_EVERY_ROW, _FIRST_MASK)], True),
            ([(_EVERY_ROW, _CLEAR), (_US, _FIRST_MASK), (_EU, _UNSERVED)], True),
            ([(_US, _CLEAR), (_EU, _CLEAR), (_EVERY_ROW, _FIRST_MASK)], None),
            ([(_US, _FIRST_MASK), (_EU, _CLEAR)], None),
            ([(_US, _UNSERVED), (_EU, _CLEAR)], None),
            ([(_US, _FIRST_MASK), (_EU, _FIRST_MASK)], False),
            ([(_US, _FIRST_MASK), (_EU, _SECOND_MASK), (_US, _UNSERVED)], False),
            ([(_EVERY_ROW, _FIRST_MASK), (_EVERY_ROW, _FIRST_MASK)], False),
        ],
    )
    # What the role's own entry says is not what the governed read uses: it decides nothing.
    @pytest.mark.parametrize("own", [None, _MASK], ids=["no mask", "masked"])
    def test_in_every_order_of_the_roles(self, members, clear, own):
        for held in itertools.permutations(members):
            caller = _role_surface(_CALLER, member_reads={1: _reads("id", *held)})
            masks = _masked("caller", own) if own else None
            read = _routed(self.QUERY, {"r": self.REPS}, caller=caller, masks=masks)
            asked = print_ast(read.document)
            assert ("customers" in asked) is (clear is not False), held
            assert (InClear("id") in asked) is (clear is None), held

    def test_a_column_no_member_read_is_held_for_is_read_by_the_masks(self):
        caller = _role_surface(_CALLER, member_reads={1: _reads("name", (_US, _CLEAR))})
        masks = _masked("caller", _MASK)
        read = _routed(self.QUERY, {"r": self.REPS}, caller=caller, masks=masks)
        assert "customers" not in print_ast(read.document)

    @pytest.mark.parametrize("masked", [False, True])
    def test_a_views_key_is_asked_of_what_the_view_reads(self, masked):
        # What it reads is followed where its SQL is put into the statement (mv.view_in_clear).
        views = {"public.customers": "SELECT id, name FROM public.people"}
        masks = _masked("caller", _MASK) if masked else None
        asked = print_ast(_routed(self.QUERY, {"r": self.REPS}, masks=masks, views=views).document)
        assert (InClear("id") in asked, "customers" in asked) == (not masked, not masked)

    @pytest.mark.parametrize("held", itertools.permutations([(_US, _FIRST_MASK), (_EU, _CLEAR)]))
    def test_one_column_of_a_composite_key(self, fed, held):
        query = _ENTITY_READ.format("... on Shipments { seq }")
        reps = [{"__typename": "Shipments", "region": "us", "seq": 1}]
        reads = {3: _reads("region", *held)}
        asked = print_ast(_read(fed, query, {"r": reps}, member_reads=reads).document)
        assert InClear("region") in asked and InClear("seq") not in asked


class TestKeyValues:
    QUERY = _ENTITY_READ.format("... on Flags { label }")

    GOOD = {
        "boolean": True,
        "uuid": "0b6f1e0e-0000-4000-8000-00000000000a",
        "integer": "1",
        "bigint": 2**70,
        "numeric(10,2)": "1.50",
        "numeric(41,0)": 1,
        "double precision": "1.5",
        "date": "0044-03-15 BC",
        "timestamp": "2026-01-02 03:04:05.5+02",
        "varchar(20)": "'; --",
    }

    def _asked(self, scalar, key_type, *values):
        surface = _role_surface(
            {"Flags": {"id": scalar, "label": GraphQLString}}, key_type=key_type
        )
        reps = [{"__typename": "Flags", "id": v} for v in values]
        return _routed(self.QUERY, {"r": reps}, caller=surface, publisher=surface)

    @pytest.mark.parametrize(
        "spelled",
        [
            "0B6F1E0E-0000-4000-8000-00000000000A",
            "{0b6f1e0e-0000-4000-8000-00000000000a}",
            "urn:uuid:0b6f1e0e-0000-4000-8000-00000000000a",
            "0b6f1e0e00004000800000000000000a",
        ],
    )
    def test_a_uuid_is_read_however_it_is_spelled(self, spelled):
        held = self.GOOD["uuid"]
        read = self._asked(GraphQLString, "uuid", spelled, held)
        assert read.variables == {"e0_id": [held]}
        found = read.answer({"data": {"e0": [{"id": held, "label": "u"}]}})["data"]["_entities"]
        assert [row["label"] for row in found] == ["u", "u"]

    @pytest.mark.parametrize(
        ("scalar", "key_type", "given", "asked"),
        [
            (GraphQLInt, "integer", "1099511627776", 1099511627776),
            (GraphQLInt, "bigint", "-07", -7),
            (GraphQLFloat, "double precision", "1.50", 1.5),
        ],
    )
    def test_a_number_written_as_text_is_asked_as_the_number(self, scalar, key_type, given, asked):
        assert self._asked(scalar, key_type, given).variables == {"e0_id": [asked]}

    def test_a_number_is_answered_however_it_is_spelled(self):
        read = self._asked(GraphQLInt, "numeric(10,2)", "1.50", 1.5, 100)
        rows = [{"id": 1.5, "label": "a"}, {"id": "100.00", "label": "b"}]
        found = read.answer({"data": {"e0": rows}})["data"]["_entities"]
        assert [row["label"] for row in found] == ["a", "a", "b"]

    def test_long_numbers_that_differ_are_two_keys(self):
        one, two = 10**40 + 1, 10**40 + 2
        read = self._asked(GraphQLInt, "numeric(41,0)", one, two, "-0.0", 0)
        assert read.variables == {"e0_id": [one, two, 0]}
        rows = [{"id": two, "label": "b"}, {"id": 0, "label": "z"}]
        found = read.answer({"data": {"e0": rows}})["data"]["_entities"]
        assert [row and row["label"] for row in found] == [None, "b", "z", "z"]

    def test_a_boolean_key_is_asked_once_for_each_value(self):
        read = self._asked(GraphQLBoolean, "boolean", *([True, False] * 50))
        assert read.variables == {"e0_0_id": True, "e0_1_id": False}

    def test_a_boolean_key_is_read(self):
        read = self._asked(GraphQLBoolean, "boolean", True, False)
        assert read.variables == {"e0_0_id": True, "e0_1_id": False}
        found = read.answer({"data": {"e0": [{"id": False, "label": "no"}]}})["data"]
        assert found["_entities"] == [None, {"__typename": "Flags", "id": False, "label": "no"}]

    @pytest.mark.parametrize(
        ("scalar", "key_type", "value"),
        [
            (GraphQLBoolean, "boolean", "yes"),
            (GraphQLBoolean, "boolean", 1),
            (GraphQLString, "uuid", "zz"),
            (GraphQLString, "uuid", 7),
            *((GraphQLInt, "integer", v) for v in ("abc", True, [1], {"a": 1}, "")),
            *((GraphQLInt, "bigint", v) for v in ("abc", "1.5")),
            *(
                (GraphQLInt, "numeric(10,2)", v)
                for v in ("abc", True, "NaN", "1_0", "1e999999999", float("inf"))
            ),
            *(
                (GraphQLString, "date", v)
                for v in ("nonsense", 5, True, "2026-02-30", "0000-01-01", "9999-01-01 BC", [1])
            ),
            *((GraphQLFloat, "double precision", v) for v in ("abc", "1e999", True)),
            *((GraphQLString, "timestamp", v) for v in ("nonsense", 5, "2026-01-02T25:00:00")),
            *((GraphQLString, "varchar(20)", v) for v in (5, True, {"a": 1}, "a\x00", "\ud800")),
        ],
    )
    def test_a_value_that_is_none_of_its_type_is_the_clients_error(self, scalar, key_type, value):
        good = self.GOOD[key_type]
        with pytest.raises(ApiError) as exc:
            self._asked(scalar, key_type, good, value)
        assert (exc.value.status_code, exc.value.code) == (400, "data.entity_key_invalid")
        assert exc.value.params["position"] == "1"

    def test_a_uuid_and_a_null_key_are_read(self):
        given = ["0b6f1e0e-0000-4000-8000-00000000000a", None]
        assert self._asked(GraphQLString, "uuid", *given).variables == {"e0_id": given}

    @pytest.mark.parametrize("given", [["None", None], [None, "None"]])
    def test_a_null_key_is_no_text(self, given):
        read = self._asked(GraphQLString, "varchar(20)", *given)
        assert read.variables == {"e0_id": given}
        found = read.answer({"data": {"e0": [{"id": "None", "label": "t"}]}})["data"]["_entities"]
        assert [row and row["label"] for row in found] == [g and "t" for g in given]

    def test_text_that_looks_like_no_uuid_is_a_text_key(self):
        assert self._asked(GraphQLString, "varchar", "zz").variables == {"e0_id": ["zz"]}


class TestAGroupTheCallersRightsRefuse:
    QUERY = _ENTITY_READ.format("... on Orders { region } ... on Customers { name }")
    REPS = [{"__typename": "Customers", "id": 10}, {"__typename": "Orders", "id": 1}]

    def test_is_null_and_the_others_are_read(self):
        read = _routed(self.QUERY, {"r": self.REPS})
        read = read.reading({"e1": read.fields()["e1"]})
        assert "customers" not in print_ast(read.document)
        assert read.variables == {"e1_id": [1]}
        assert read.answer({"data": {"e1": [{"id": 1, "region": "us"}]}})["data"] == {
            "_entities": [None, {"__typename": "Orders", "id": 1, "region": "us"}]
        }

    def test_all_of_them_read_nothing(self):
        read = _routed(self.QUERY, {"r": self.REPS}).reading({})
        assert read.document is None
        assert read.answer({"data": {}}) == {"data": {"_entities": [None, None]}}


class TestAPartTheCallersRightsRefuse:
    """A nested field whose read is refused is null by itself; what it is nested in is answered."""

    SHAPE = {
        "Orders": {
            "id": GraphQLInt,
            "region": GraphQLString,
            "pay": "Pays",
            "customer": "Customers",
        },
        "Customers": {"id": GraphQLInt, "name": GraphQLString, "pay": "Pays", "last": "Orders"},
        "Pays": {"id": GraphQLInt, "total": GraphQLInt},
    }

    def _answered(self, selection: str, refused: str, row: dict, typename="Orders"):
        """The entity 1 as answered, and what is read of it, where a read that names ``refused`` is
        refused; ``row``: what the read gives."""
        surface = _role_surface(self.SHAPE)
        query = _ENTITY_READ.format(f"... on {typename} {{ {selection} }}")
        read = _routed(
            query,
            {"r": [{"__typename": typename, "id": 1}]},
            caller=surface,
            published=self.SHAPE,
        )
        (group,) = read.groups

        async def judge(field) -> bool:
            assert not validate(
                surface.schema, read.reading({"e0": field}).document
            )  # each read judged is one the caller's schema holds
            return refused in print_ast(field)

        of = surface.schema.type_map[typename]
        field = asyncio.run(
            fed_mod.without_refused(read.fields()["e0"], group.hidden, of, set(self.SHAPE), judge)
        )
        if field is None:
            return None, read.reading({}).answer({"data": {}})["data"]["_entities"]
        read = read.reading({"e0": field})
        return print_ast(read.document), read.answer({"data": {"e0": [row]}})["data"]["_entities"]

    def test_one_level_down(self):
        sent, found = self._answered(
            "region pay { total } customer { name }",
            "pay",
            {"id": 1, "region": "us", "customer": {"name": "Ann"}},
        )
        assert "pay" not in sent
        assert found == [
            {
                "__typename": "Orders",
                "region": "us",
                "pay": None,
                "customer": {"name": "Ann"},
                "id": 1,
            }
        ]

    def test_two_levels_down(self):
        row = {"id": 1, "customer": {"name": "Ann"}}
        sent, found = self._answered("customer { name p: pay { total } }", "p: pay", row)
        assert "pay" not in sent
        assert found == [{"__typename": "Orders", "customer": {"name": "Ann", "p": None}, "id": 1}]

    def test_all_that_is_asked_of_a_nested_row(self):
        row = {"id": 1, "customer": {"__typename": "Customers"}}
        sent, found = self._answered("customer { pay { total } }", "pay", row)
        assert "pay" not in sent
        assert found == [{"__typename": "Orders", "customer": {"pay": None}, "id": 1}]

    def test_a_nested_row_itself(self):
        sent, found = self._answered(
            "region customer { name last { id } }", "customer", {"id": 1, "region": "us"}
        )
        assert "customer" not in sent
        assert found == [{"__typename": "Orders", "region": "us", "customer": None, "id": 1}]

    def test_the_entity_itself(self):
        assert self._answered("region pay { total }", "region", {}) == (None, [None])
        assert self._answered("region", "region", {}) == (None, [None])


class TestAFragmentIsReadOncePerSelectionSet:
    @pytest.mark.parametrize("levels", [20, 60])
    @pytest.mark.parametrize("where", ["root", "_entities", "nested"])
    def test_the_work_grows_with_the_document(self, monkeypatch, levels, where):
        looked: list[int] = []
        included = fed_mod._Seen._included

        def counted(self, node):
            looked.append(1)
            if len(looked) > 100 * levels:
                pytest.fail("the work doubles at each level")
            return included(self, node)

        monkeypatch.setattr(fed_mod._Seen, "_included", counted)
        spreads = " ".join(
            f"fragment F{i} on Orders {{ ...F{i + 1} ...F{i + 1} }}" for i in range(levels)
        )
        last = f"fragment F{levels} on Orders {{ id note }}"
        if where == "_entities":
            query = f"{_ENTITY_READ.format('...F0')} {spreads} {last}"
            read = _routed(query, {"r": [{"__typename": "Orders", "id": 1}]})
        else:
            asked = "...F0" if where == "root" else "... { ...F0 } ... { ...F0 }"
            read = _routed(f"{{ orders {{ {asked} }} }} {spreads} {last}")
        assert "id" in print_ast(read.document) and "note" not in print_ast(read.document)

    def test_one_skipped_where_it_is_spread_first_is_read_where_it_is_spread_next(self):
        read = _routed(
            "{ orders { ...F @skip(if: true) ...F note } } fragment F on Orders { region }"
        )
        assert "region" in print_ast(read.document)


class TestAnErrorNamesNoKeyTheCallerCannotSee:
    @pytest.mark.parametrize(
        ("type_name", "caller", "masks"),
        [
            ("Payouts", None, None),
            ("Orders", ({"Orders": {"region": GraphQLString}}, ("Orders",)), None),
            ("Customers", None, _masked("caller", _CONSTANT)),
        ],
        ids=["type unseen", "key unseen", "key masked"],
    )
    def test_representation_with_no_key_is_null(self, type_name, caller, masks):
        read = _routed(
            _ENTITY_READ.format("__typename"),
            {"r": [{"__typename": type_name}]},
            caller=_role_surface(*caller) if caller else None,
            masks=masks,
        )
        assert read.answer({"data": {}}) == {"data": {"_entities": [None]}}


class TestTheRequestsOwnVariableNames:
    REPS = [{"__typename": "Orders", "id": 1}]

    def _asked(self, declared: str, condition: str, given):
        query = (
            f"query ($r: [_Any!]!, $e0_id: {declared}) {{ _entities(representations: $r) {{"
            f" ... on Orders {{ customer(where: {{id: {{{condition}: $e0_id}}}}) {{ name }} }} }} }}"
        )
        return _routed(query, {"r": self.REPS, "e0_id": given})

    def test_of_the_key_lists_own_type(self):
        read = self._asked("[Int!]", "in", [99])
        assert read.variables == {"e0_id": [99], "_e0_id": [1]}
        printed = print_ast(read.document)
        assert "orders(where: {id: {in: $_e0_id}}" in printed
        assert "customer(where: {id: {in: $e0_id}})" in printed

    def test_of_another_type(self):
        read = self._asked("Int", "eq", 99)
        assert read.variables == {"e0_id": 99, "_e0_id": [1]}


class TestRootFieldsAsTheCaller:
    def test_answered_in_the_order_asked(self):
        read = _routed("{ orders { note id customer { email name } region } payouts { id } }")
        row = {"id": 1, "customer": {"name": "Ada"}, "region": "us"}
        data = read.answer({"data": {"orders": [row]}})["data"]
        assert list(data) == ["orders", "payouts"]
        assert list(data["orders"][0]) == ["note", "id", "customer", "region"]
        assert list(data["orders"][0]["customer"]) == ["email", "name"]

    def test_a_fragment_on_another_type_asks_nothing(self):
        read = _routed("{ orders { note ... on _Entity { ... on Customers { name email } } } }")
        assert "name" not in print_ast(read.document).replace("__typename", "")
        answer = read.answer({"data": {"orders": [{"__typename": "Orders"}]}})
        assert answer == {"data": {"orders": [{"note": None}]}}

    @pytest.mark.parametrize("directive", ["include", "skip"])
    def test_a_directives_missing_variable_is_the_clients_error(self, directive):
        query = f"query ($a: Boolean!) {{ orders {{ id note @{directive}(if: $a) }} }}"
        with pytest.raises(GraphQLDocumentError) as exc:
            _routed(query)
        assert "$a" in exc.value.messages[0]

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

    @pytest.mark.parametrize(
        "asked",
        [
            "__typename",
            "__schema { queryType { name } }",
            '__type(name: "Payouts") { name }',
            "... { __schema { queryType { name } } }",
        ],
    )
    def test_introspection_beside_data(self, asked):
        assert _routed(f"{{ {asked} orders {{ note }} }}") is None

    def test_declared_role_whose_surface_does_not_build(self):
        def fails():
            raise RuntimeError("no such column")

        unbuilt = LazySurface("publisher", fails)
        assert _routed("{ orders { id note } }", publisher=unbuilt) is None

    def test_declared_role_with_no_query_fields(self):
        empty = RoleSurface(schema=GraphQLSchema(), context=_role_surface({}).context)
        assert _routed("{ orders { id note } }", publisher=empty) is None

    def test_several_operations(self):
        assert _routed("query A { orders { note } } query B { orders { id } }") is None
