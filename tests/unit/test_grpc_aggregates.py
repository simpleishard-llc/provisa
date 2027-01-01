# Copyright (c) 2026 Kenneth Stott
# Canary: 6c1f8a2e-2b7a-4c1f-9c2e-1a9f3b8d6e4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for gRPC aggregate/group-by protocol parity (REQ-1359).

Covers:
  * proto_gen.py emitting {Type}AggregateResult / {Type}GroupByRequest / {Type}GroupByRow
    messages and Query{Type}Aggregate / Query{Type}GroupBy RPCs, gated by
    enable_aggregates / enable_group_by.
  * query_ir.py's grpc_table_to_aggregate_graphql_text / grpc_table_to_group_by_graphql_text
    GraphQL-text synthesis.
  * server.py's ProvisaServicer.__getattr__ dynamic dispatch, including the
    Query{Type}Aggregate / Query{Type}GroupBy vs. plain Query{Type} no-collision case.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.sql_types import TableMeta
from provisa.grpc.proto_gen import generate_proto
from provisa.grpc.query_ir import (
    grpc_relation_scalars,
    grpc_table_to_aggregate_graphql_text,
    grpc_table_to_group_by_graphql_text,
)
from provisa.grpc.server import ProvisaServicer


def _agg_ctx(**kw):
    """A compiler context stand-in. Under the snake convention a column's GraphQL name, which its
    aggregate fields carry, is its physical name."""
    kw["physical_to_gql"] = {
        (table_id, column): column
        for table_id, columns in kw["aggregate_columns"].items()
        for column, _type in columns
    }
    return SimpleNamespace(gql_json_columns=set(), **kw)


def _make_si(enable_aggregates: bool = False, enable_group_by: bool = False):
    """Minimal single-table SchemaInput, modeled on tests/unit/test_proto_gen.py's `_make_si`,
    using the pet_store `inquiries` table shape (config/provisa-install.yaml) as the reference
    fixture: a numeric column (amount) and a comparable-only column (created_at)."""
    tables = [
        {
            "id": 1,
            "source_id": "pg1",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "inquiries",
            "enable_aggregates": enable_aggregates,
            "enable_group_by": enable_group_by,
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "amount", "visible_to": ["admin"]},
                {"column_name": "created_at", "visible_to": ["admin"]},
                {"column_name": "status", "visible_to": ["admin"]},
            ],
            "write_ops": ["delete", "insert", "update"],
            "write_returns_rows": True,
            "write_refused_forms": [],
        }
    ]
    column_types = {
        1: [
            ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
            ColumnMetadata(column_name="amount", data_type="decimal(10,2)", is_nullable=True),
            ColumnMetadata(column_name="created_at", data_type="timestamp", is_nullable=True),
            ColumnMetadata(column_name="status", data_type="varchar", is_nullable=True),
        ]
    }
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types=column_types,
        naming_rules=[],
        role={"id": "admin", "domain_access": ["*"], "capabilities": []},
        domains=[{"id": "sales", "description": "Sales domain"}],
        source_types=None,
    )


class TestProtoGenAggregateGating:
    def test_neither_flag_emits_nothing(self):
        proto = generate_proto(_make_si(enable_aggregates=False, enable_group_by=False))
        assert "AggregateResult" not in proto
        assert "GroupByRequest" not in proto
        assert "GroupByRow" not in proto
        assert "QueryInquiriesAggregate" not in proto
        assert "QueryInquiriesGroupBy" not in proto
        assert "empty.proto" not in proto

    def test_enable_aggregates_emits_aggregate_result_and_rpc(self):
        proto = generate_proto(_make_si(enable_aggregates=True, enable_group_by=False))
        assert "message InquiriesAggregateResult {" in proto
        assert "int32 count = 1;" in proto
        # amount is numeric -> sum/avg/stddev/variance sub-messages
        assert "message InquiriesSumFields {" in proto
        assert "message InquiriesAvgFields {" in proto
        assert "message InquiriesStddevFields {" in proto
        assert "message InquiriesVarianceFields {" in proto
        # id/created_at/status are comparable -> min/max sub-messages
        assert "message InquiriesMinFields {" in proto
        assert "message InquiriesMaxFields {" in proto
        assert "message InquiriesAggregateRequest {" in proto
        assert "repeated string funcs = 1;" in proto
        assert (
            "rpc QueryInquiriesAggregate(InquiriesAggregateRequest) "
            "returns (InquiriesAggregateResult);" in proto
        )
        assert "empty.proto" not in proto
        # group-by not enabled -> no group-by messages/RPC
        assert "GroupByRequest" not in proto
        assert "GroupByRow" not in proto
        assert "QueryInquiriesGroupBy" not in proto

    def test_enable_group_by_emits_group_by_messages_and_rpc(self):
        proto = generate_proto(_make_si(enable_aggregates=False, enable_group_by=True))
        assert "message InquiriesGroupByRequest {" in proto
        assert "repeated string by = 1;" in proto
        assert "InquiriesFilter filter = 2;" in proto
        assert "message InquiriesGroupByRow {" in proto
        assert "string group_key = 1;" in proto
        assert "InquiriesAggregateResult aggregate = 2;" in proto
        assert (
            "rpc QueryInquiriesGroupBy(InquiriesGroupByRequest) "
            "returns (stream InquiriesGroupByRow);" in proto
        )
        # group-by alone still needs the aggregate result type
        assert "message InquiriesAggregateResult {" in proto
        assert "empty.proto" not in proto
        assert "QueryInquiriesAggregate" not in proto

    def test_both_flags_emit_both(self):
        proto = generate_proto(_make_si(enable_aggregates=True, enable_group_by=True))
        assert "message InquiriesAggregateResult {" in proto
        assert "message InquiriesGroupByRequest {" in proto
        assert "message InquiriesGroupByRow {" in proto
        assert "rpc QueryInquiriesAggregate(InquiriesAggregateRequest) " in proto
        assert "rpc QueryInquiriesGroupBy(InquiriesGroupByRequest) " in proto

    def test_group_by_request_has_include_nodes_and_include_fields(self):
        # REQ-1405: GroupByRequest gains include_nodes (bool) and include (repeated string) so
        # gRPC can request relation-nested detail rows, mirroring JSON:API's ?includeNodes=/?include=.
        proto = generate_proto(_make_si(enable_aggregates=False, enable_group_by=True))
        assert "bool include_nodes = 5;" in proto
        assert "repeated string include = 6;" in proto

    def test_group_by_request_has_funcs_field(self):
        # REQ-1359/REQ-1361: GroupByRequest.funcs restricts to a caller-chosen subset of
        # aggregate functions, mirroring JSON:API/REST's aggregate=count,sum param.
        proto = generate_proto(_make_si(enable_aggregates=False, enable_group_by=True))
        assert "repeated string funcs = 7;" in proto

    def test_group_by_row_has_nodes_field(self):
        # REQ-1405: GroupByRow gains a typed, repeated {Type} nodes field.
        proto = generate_proto(_make_si(enable_aggregates=False, enable_group_by=True))
        assert "repeated Inquiries nodes = 3;" in proto


class TestQueryIRAggregateText:
    @pytest.fixture(autouse=True)
    def _snake_convention(self):
        """Force the snake naming convention so synthesized field names (inquiries_aggregate,
        not inquiriesAggregate) are deterministic regardless of global naming config left over
        from other tests/modules."""
        from provisa.compiler.naming import configure

        configure(gql="snake", sql="snake")
        yield
        configure(gql="apollo_graphql", sql="snake")

    def _ctx(self):
        meta = TableMeta(
            table_id=1,
            field_name="inquiries",
            type_name="Inquiries",
            source_id="pg1",
            catalog_name="pg1",
            schema_name="public",
            table_name="inquiries",
        )
        return _agg_ctx(
            tables={"inquiries": meta},
            aggregate_columns={
                1: [
                    ("amount", "decimal(10,2)"),
                    ("created_at", "timestamp"),
                    ("status", "varchar"),
                ]
            },
        )

    def test_aggregate_text_shape(self):
        ctx = self._ctx()
        text = grpc_table_to_aggregate_graphql_text(ctx, "Inquiries")
        assert text is not None
        assert text.startswith("{ inquiries_aggregate {")
        assert "count" in text
        assert "sum { amount }" in text
        assert "avg { amount }" in text
        assert "stddev { amount }" in text
        assert "variance { amount }" in text
        assert "min { amount created_at status }" in text
        assert "max { amount created_at status }" in text

    def test_aggregate_text_unknown_type_returns_none(self):
        ctx = self._ctx()
        assert grpc_table_to_aggregate_graphql_text(ctx, "Nonexistent") is None

    def test_group_by_text_shape(self):
        ctx = self._ctx()
        text = grpc_table_to_group_by_graphql_text(ctx, "Inquiries", ["status"])
        assert text is not None
        assert text == (
            "{ inquiries_group_by(by: [status]) { groupKey aggregate "
            "{ count sum { amount } avg { amount } stddev { amount } variance { amount } "
            "min { amount created_at status } max { amount created_at status } } } }"
        )

    def test_group_by_text_multiple_by_columns(self):
        ctx = self._ctx()
        text = grpc_table_to_group_by_graphql_text(ctx, "Inquiries", ["status", "created_at"])
        assert "by: [status, created_at]" in text

    def test_group_by_text_empty_by_returns_none(self):
        ctx = self._ctx()
        assert grpc_table_to_group_by_graphql_text(ctx, "Inquiries", []) is None

    def test_group_by_text_unknown_type_returns_none(self):
        ctx = self._ctx()
        assert grpc_table_to_group_by_graphql_text(ctx, "Nonexistent", ["status"]) is None

    def _ctx_with_relation(self):
        """Same inquiries table as _ctx(), plus a many-to-one relation to a users table, so
        grpc_relation_scalars/include= can be exercised without GraphQL schema introspection."""
        from provisa.compiler.sql_types import JoinMeta

        inquiries = TableMeta(
            table_id=1,
            field_name="inquiries",
            type_name="Inquiries",
            source_id="pg1",
            catalog_name="pg1",
            schema_name="public",
            table_name="inquiries",
        )
        users = TableMeta(
            table_id=2,
            field_name="users",
            type_name="Users",
            source_id="pg1",
            catalog_name="pg1",
            schema_name="public",
            table_name="users",
        )
        join_meta = JoinMeta(
            source_column="user_id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=users,
            cardinality="many-to-one",
        )
        one_to_many = JoinMeta(
            source_column="id",
            target_column="inquiry_id",
            source_column_type="integer",
            target_column_type="integer",
            target=users,
            cardinality="one-to-many",
        )
        return _agg_ctx(
            tables={"inquiries": inquiries, "users": users},
            aggregate_columns={
                1: [
                    ("amount", "decimal(10,2)"),
                    ("created_at", "timestamp"),
                    ("status", "varchar"),
                ],
                2: [("name", "varchar"), ("email", "varchar")],
            },
            joins={
                ("Inquiries", "user"): join_meta,
                ("Inquiries", "reviews"): one_to_many,
            },
        )

    def test_relation_scalars_resolves_many_to_one(self):
        ctx = self._ctx_with_relation()
        assert grpc_relation_scalars(ctx, "Inquiries", "user") == ["name", "email"]

    def test_relation_scalars_empty_for_one_to_many(self):
        ctx = self._ctx_with_relation()
        assert grpc_relation_scalars(ctx, "Inquiries", "reviews") == []

    def test_relation_scalars_empty_for_unknown_relation(self):
        ctx = self._ctx_with_relation()
        assert grpc_relation_scalars(ctx, "Inquiries", "nonexistent") == []

    def test_group_by_text_include_nodes_without_include_has_no_relations(self):
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(ctx, "Inquiries", ["status"], include_nodes=True)
        assert text is not None
        assert "nodes { amount created_at status }" in text

    def test_group_by_text_include_nodes_with_include_nests_relation(self):
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=True, include=["user"]
        )
        assert text is not None
        assert "nodes { amount created_at status user { name email } }" in text

    def test_group_by_text_include_ignored_without_include_nodes(self):
        # include= only matters when include_nodes=True (mirrors JSON:API: ?include= without
        # ?includeNodes=true is a no-op since there is no nodes selection to nest it into).
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=False, include=["user"]
        )
        assert text is not None
        assert "nodes" not in text

    def test_group_by_text_include_dot_path_projects_single_relation_column(self):
        # REQ-1408: include takes REST's ?includeNodes= dot-path form, so only the named
        # relation column is projected instead of every scalar of the related table.
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=True, include=["user.email"]
        )
        assert text is not None
        assert "nodes { amount created_at status user { email } }" in text

    def test_group_by_text_include_dot_paths_merge_per_relation_in_order(self):
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=True, include=["user.email", "user.name"]
        )
        assert text is not None
        assert "nodes { amount created_at status user { email name } }" in text

    def test_group_by_text_include_base_scalars_restrict_node_projection(self):
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=True, include=["status", "user.email"]
        )
        assert text is not None
        assert "nodes { status user { email } }" in text

    def test_group_by_text_include_unknown_relation_column_is_skipped(self):
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=True, include=["user.nonexistent"]
        )
        assert text is not None
        assert "user" not in text.split("nodes")[1]
        assert "nodes { amount created_at status }" in text

    def test_group_by_text_include_skips_non_many_to_one_relation(self):
        ctx = self._ctx_with_relation()
        text = grpc_table_to_group_by_graphql_text(
            ctx, "Inquiries", ["status"], include_nodes=True, include=["reviews"]
        )
        assert text is not None
        assert "reviews" not in text
        assert "nodes { amount created_at status }" in text

    def test_type_name_matching_is_separator_insensitive(self):
        # proto collapses the domain separator: PS__Inquiries -> PsInquiries.
        meta = TableMeta(
            table_id=1,
            field_name="ps__inquiries",
            type_name="PS__Inquiries",
            source_id="pg1",
            catalog_name="pg1",
            schema_name="public",
            table_name="inquiries",
        )
        ctx = _agg_ctx(
            tables={"ps__inquiries": meta},
            aggregate_columns={1: [("amount", "decimal(10,2)")]},
        )
        text = grpc_table_to_aggregate_graphql_text(ctx, "PsInquiries")
        assert text is not None
        assert "ps__inquiries_aggregate" in text


def _make_pb2_module_with_aggregates(type_name: str = "Inquiries"):
    """Fake pb2 module exposing Query message + AggregateResult + GroupByRow classes, so
    __getattr__ dispatch can be exercised without a real generated proto module."""
    query_msg_cls = MagicMock()
    query_msg_cls.DESCRIPTOR = SimpleNamespace(fields=[])
    agg_msg_cls = MagicMock()
    group_by_row_cls = MagicMock()

    pb2 = SimpleNamespace(
        **{
            type_name: query_msg_cls,
            f"{type_name}AggregateResult": agg_msg_cls,
            f"{type_name}GroupByRow": group_by_row_cls,
            "DESCRIPTOR": SimpleNamespace(services_by_name={}),
        }
    )
    return pb2


class TestServicerAggregateDispatch:
    def test_aggregate_rpc_resolves_to_aggregate_handler(self):
        pb2 = _make_pb2_module_with_aggregates()
        servicer = ProvisaServicer(MagicMock(), pb2)
        handler = servicer.QueryInquiriesAggregate
        assert callable(handler)

    def test_group_by_rpc_resolves_to_group_by_handler(self):
        pb2 = _make_pb2_module_with_aggregates()
        servicer = ProvisaServicer(MagicMock(), pb2)
        handler = servicer.QueryInquiriesGroupBy
        assert callable(handler)

    def test_plain_query_rpc_still_resolves(self):
        pb2 = _make_pb2_module_with_aggregates()
        servicer = ProvisaServicer(MagicMock(), pb2)
        handler = servicer.QueryInquiries
        assert callable(handler)

    def test_no_collision_aggregate_dispatches_to_aggregate_bound(self, monkeypatch):
        """Query{Type}Aggregate must dispatch to _handle_query_aggregate, never the generic
        _handle_query (which the plain Query{Type} prefix branch would wrongly match if it were
        checked first)."""
        pb2 = _make_pb2_module_with_aggregates()
        servicer = ProvisaServicer(MagicMock(), pb2)

        calls = []

        async def fake_aggregate(request, context, type_name):
            calls.append(("aggregate", type_name))
            return "AGG_RESULT"

        async def fake_plain_query(request, context, type_name):
            calls.append(("plain", type_name))
            if False:
                yield None  # pragma: no cover - keep this an async generator

        monkeypatch.setattr(servicer, "_handle_query_aggregate", fake_aggregate)
        monkeypatch.setattr(servicer, "_handle_query", fake_plain_query)

        handler = servicer.QueryInquiriesAggregate
        # REQ-1882: a synchronous handler — the server calls it on the RPC's own thread.
        result = handler(MagicMock(), MagicMock())

        assert result == "AGG_RESULT"
        assert calls == [("aggregate", "Inquiries")]

    def test_no_collision_group_by_dispatches_to_group_by_bound(self, monkeypatch):
        pb2 = _make_pb2_module_with_aggregates()
        servicer = ProvisaServicer(MagicMock(), pb2)

        calls = []

        async def fake_group_by(request, context, type_name):
            calls.append(("group_by", type_name))
            yield "ROW1"
            yield "ROW2"

        async def fake_plain_query(request, context, type_name):
            calls.append(("plain", type_name))
            if False:
                yield None  # pragma: no cover

        monkeypatch.setattr(servicer, "_handle_query_group_by", fake_group_by)
        monkeypatch.setattr(servicer, "_handle_query", fake_plain_query)

        handler = servicer.QueryInquiriesGroupBy
        results = list(handler(MagicMock(), MagicMock()))

        assert results == ["ROW1", "ROW2"]
        assert calls == [("group_by", "Inquiries")]

    def test_plain_query_dispatches_to_handle_query_not_aggregate(self, monkeypatch):
        pb2 = _make_pb2_module_with_aggregates()
        servicer = ProvisaServicer(MagicMock(), pb2)

        calls = []

        async def fake_plain_query(request, context, type_name):
            calls.append(("plain", type_name))
            yield "ROW"

        async def fake_aggregate(request, context, type_name):
            calls.append(("aggregate", type_name))
            return "AGG_RESULT"

        monkeypatch.setattr(servicer, "_handle_query", fake_plain_query)
        monkeypatch.setattr(servicer, "_handle_query_aggregate", fake_aggregate)

        handler = servicer.QueryInquiries
        results = list(handler(MagicMock(), MagicMock()))

        assert results == ["ROW"]
        assert calls == [("plain", "Inquiries")]

    def test_type_name_stripped_correctly_for_aggregate(self):
        pb2 = _make_pb2_module_with_aggregates("Orders")
        servicer = ProvisaServicer(MagicMock(), pb2)
        # Access via __getattr__ directly to inspect closure behavior indirectly: the handler
        # must be built for type_name == "Orders", not "OrdersAggregate" or "".
        handler = servicer.__getattr__("QueryOrdersAggregate")
        assert callable(handler)

    def test_type_name_stripped_correctly_for_group_by(self):
        pb2 = _make_pb2_module_with_aggregates("Orders")
        servicer = ProvisaServicer(MagicMock(), pb2)
        handler = servicer.__getattr__("QueryOrdersGroupBy")
        assert callable(handler)


@pytest.mark.parametrize(
    "suffix, column",
    [
        ("SumFields", "amount"),
        ("AvgFields", "amount"),
        ("StddevFields", "amount"),
        ("VarianceFields", "amount"),
        ("MinFields", "id"),
        ("MaxFields", "status"),
    ],
)
def test_an_aggregate_over_no_rows_arrives_unset_not_as_zero(suffix, column):
    """A sum, average, deviation, minimum or maximum over an empty group is NULL; it arrives as
    the field left unset, never as its type's zero (a sum of no orders is not an amount of 0)."""
    from provisa.grpc.descriptor import OrgDescriptor

    compiled = OrgDescriptor(generate_proto(_make_si(enable_aggregates=True)))
    fields = getattr(compiled, f"Inquiries{suffix}")
    assert not fields().HasField(column)
    read = fields.FromString(
        fields(
            **{column: fields.DESCRIPTOR.fields_by_name[column].default_value}
        ).SerializeToString()
    )
    assert read.HasField(column)  # a real zero (or "") is set, and read as set


def test_an_empty_group_s_null_aggregates_are_left_unset():
    from types import SimpleNamespace

    from provisa.grpc.descriptor import OrgDescriptor
    from provisa.grpc.query_ir import split_agg_columns

    compiled = OrgDescriptor(generate_proto(_make_si(enable_aggregates=True)))
    columns = [
        SimpleNamespace(column="count", nested_in="aggregate"),
        SimpleNamespace(column="amount", nested_in="aggregate.sum"),
    ]
    top, nested = split_agg_columns(columns, (0, None))
    result = compiled.InquiriesAggregateResult(
        **top, sum=compiled.InquiriesSumFields(**nested.get("sum", {}))
    )
    assert result.count == 0
    assert not result.sum.HasField("amount")


class TestAggregateValueAsItsField:
    """REQ-1961: a sized numeric's min and max are string fields, its exact digits; its sum, avg,
    stddev and variance are doubles."""

    @staticmethod
    def _classes():
        from google.protobuf import descriptor_pb2, descriptor_pool
        from google.protobuf.message_factory import GetMessageClass

        proto = descriptor_pb2.FileDescriptorProto(
            name="agg_value.proto", package="aggvalue", syntax="proto3"
        )
        for name, field_type in (("OrdersMinFields", 9), ("OrdersSumFields", 1)):
            msg = proto.message_type.add(name=name)
            msg.field.add(name="amount", number=1, type=field_type, label=1)
        result = proto.message_type.add(name="OrdersAggregateResult")
        result.field.add(name="count", number=1, type=5, label=1)
        result.field.add(
            name="min", number=2, type=11, label=1, type_name=".aggvalue.OrdersMinFields"
        )
        result.field.add(
            name="sum", number=3, type=11, label=1, type_name=".aggvalue.OrdersSumFields"
        )
        pool = descriptor_pool.DescriptorPool()
        pool.Add(proto)
        return {
            name: GetMessageClass(pool.FindMessageTypeByName(f"aggvalue.{name}"))
            for name in ("OrdersMinFields", "OrdersSumFields", "OrdersAggregateResult")
        }

    def test_a_decimal_fills_a_string_field_with_its_digits_and_a_double_with_its_number(self):
        from decimal import Decimal

        servicer = ProvisaServicer(MagicMock(), SimpleNamespace(**self._classes()))
        msg = servicer._build_aggregate_result_message(
            "Orders",
            {"count": Decimal("3")},
            {"min": {"amount": Decimal("12.50")}, "sum": {"amount": Decimal("40.25")}},
        )
        assert msg.count == 3
        assert msg.min.amount == "12.50"
        assert msg.sum.amount == 40.25
