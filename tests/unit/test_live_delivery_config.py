# Copyright (c) 2026 Kenneth Stott
# Canary: e66bec32-27a9-498a-a10e-f9ba89ab99be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Unit tests for per-table live delivery config: validation + DB reconcile.

Covers REQ-565/813/814 — ``strategy`` selects the delta-capture mechanism
(poll|native|debezium|kafka), capability-gated by source type; poll routes
through Trino; debezium/kafka inherit transport from the source cdc block; and
admin-persisted live config drives the engine via reconcile.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from provisa.core.config_loader import _validate_table_live_delivery
from provisa.core.models import SourceCdcConfig


class _Row(SimpleNamespace):
    """A fetched row: attributes like a SQLAlchemy ``Row``, and its ``_mapping`` too
    (glossary.library_table reads the row as a mapping)."""

    @property
    def _mapping(self) -> dict:
        return vars(self)


# The validator reads the block's registry settings (REQ-1951), so the stand-in is the real model.
_CDC = SourceCdcConfig(bootstrap_servers="kafka:9092", topic_prefix="dbz")


def _cfg(
    *,
    strategy,
    watermark_column=None,
    source_type="postgresql",
    kafka=None,
    source_cdc=None,
):
    live = SimpleNamespace(strategy=strategy, watermark_column=watermark_column, kafka=kafka)
    table = SimpleNamespace(table_name="orders", source_id="s1", live=live)
    source = SimpleNamespace(id="s1", type=source_type, cdc=source_cdc)
    return SimpleNamespace(tables=[table], sources=[source])


class TestValidateLiveDelivery:
    def test_poll_without_watermark_raises(self):
        with pytest.raises(ValueError, match="live.strategy=poll requires watermark_column"):
            _validate_table_live_delivery(_cfg(strategy="poll", watermark_column=None))

    def test_poll_with_watermark_ok(self):
        # poll is allowed on any federated SQL source.
        _validate_table_live_delivery(
            _cfg(strategy="poll", watermark_column="updated_at", source_type="snowflake")
        )

    def test_native_on_postgres_ok(self):
        _validate_table_live_delivery(_cfg(strategy="native", source_type="postgresql"))

    def test_native_on_mongodb_ok(self):
        _validate_table_live_delivery(_cfg(strategy="native", source_type="mongodb"))

    def test_debezium_on_postgres_with_cdc_ok(self):
        _validate_table_live_delivery(
            _cfg(strategy="debezium", source_type="postgresql", source_cdc=_CDC)
        )

    def test_debezium_on_postgres_without_cdc_raises(self):
        with pytest.raises(ValueError, match="requires source-level cdc transport"):
            _validate_table_live_delivery(
                _cfg(strategy="debezium", source_type="postgresql", source_cdc=None)
            )

    def test_kafka_without_params_raises(self):
        with pytest.raises(ValueError, match="requires a kafka params block"):
            _validate_table_live_delivery(
                _cfg(strategy="kafka", source_type="postgresql", kafka=None, source_cdc=_CDC)
            )

    @pytest.mark.parametrize("stype", ["snowflake", "sqlite", "mongodb"])
    def test_debezium_unsupported_source_types_raise(self, stype):
        with pytest.raises(ValueError, match="not supported for source type"):
            _validate_table_live_delivery(_cfg(strategy="debezium", source_type=stype))

    def test_native_unsupported_on_rdbms_raises(self):
        # A non-PG RDBMS has no native push mechanism → only poll/debezium/kafka.
        with pytest.raises(ValueError, match="not supported for source type"):
            _validate_table_live_delivery(_cfg(strategy="native", source_type="mysql"))


class TestReconcileLiveEngine:
    @pytest.mark.asyncio
    async def test_builds_governed_poll_specs(self):
        from provisa.api import app as app_mod
        from provisa.api import app_rebuild

        # REQ-932: reconcile keys off change_signal (legacy live.strategy read through) + the
        # top-level watermark_column.
        rows = [
            {
                "id": 11,
                "source_id": "sales-db",
                "schema_name": "public",
                "table_name": "orders",
                "change_signal": None,  # inherit; legacy live.strategy=poll → ttl (a poll signal)
                "watermark_column": "updated_at",
                "live": {
                    "strategy": "poll",
                    "watermark_column": "updated_at",
                    "poll_interval": 20,
                    "outputs": [
                        {
                            "type": "kafka",
                            "topic": "orders",
                            "bootstrap_servers": "k:9092",
                            "key_column": "id",
                            "role": "publisher",
                        }
                    ],
                },
            },
            # debezium rows are handled by providers, not the poll engine → excluded
            {
                "id": 12,
                "source_id": "pg",
                "schema_name": "public",
                "table_name": "events",
                "change_signal": None,
                "watermark_column": "ts",
                "live": {"strategy": "debezium", "watermark_column": "ts"},
            },
        ]
        conn = AsyncMock()
        _result = MagicMock()
        _result.fetchall.return_value = [MagicMock(_mapping=r) for r in rows]
        conn.execute_core = AsyncMock(return_value=_result)
        engine = MagicMock()
        engine.org_id = "default"  # the deployment org's engine, reconciled by its own rebuild

        with patch.object(app_mod, "state", SimpleNamespace(live_engine=engine)):
            await app_rebuild._reconcile_live_engine(conn)

        engine.reconcile.assert_called_once()
        specs = engine.reconcile.call_args.args[0]
        assert len(specs) == 1
        spec = specs[0]
        assert spec.query_id == "sales-db.orders"
        # REQ-286: the spec names the model table, read governed per key -- never a raw
        # physical statement fanned out to every subscriber.
        assert spec.table_id == 11
        assert spec.watermark_column == "updated_at"
        assert spec.poll_interval == 20
        assert spec.kafka_outputs == [
            {
                "bootstrap_servers": "k:9092",
                "topic": "orders",
                "key_column": "id",
                "role": "publisher",
            }
        ]

    @pytest.mark.asyncio
    async def test_no_engine_is_noop(self):
        from provisa.api import app as app_mod
        from provisa.api import app_rebuild

        conn = AsyncMock()
        with patch.object(app_mod, "state", SimpleNamespace(live_engine=None)):
            await app_rebuild._reconcile_live_engine(conn)
        conn.fetch.assert_not_called()


@asynccontextmanager
async def _no_transaction():
    yield


def _result_of(stmt, empty):
    """``empty`` for a statement, except the reads of the saved table's own row (its key is asked
    for, so the row exists). The table is no view: it has no definition (view_sql), so it
    projects no key of another table (class_identifiers.projected_keys)."""
    if str(stmt).startswith(
        (
            "SELECT registered_tables.id, registered_tables.unique_constraints",
            "SELECT registered_tables.id, registered_tables.view_sql, registered_tables.domain_id \nFROM",
        )
    ):
        # class_identifiers.table_identifiers_of: it declares no unique constraint either
        own = MagicMock()
        own.fetchall.return_value = [
            SimpleNamespace(id=1, unique_constraints=[], view_sql=None, domain_id="default")
        ]
        return own
    if str(stmt).startswith("SELECT sources.type"):
        # REQ-1375: the first registration asks its source's type for the tags it supplies; a
        # postgresql source supplies none.
        source = MagicMock()
        source.scalar_one.return_value = "postgresql"
        return source
    if "registered_tables.view_sql" in str(stmt) and str(stmt).lstrip().upper().startswith(
        "SELECT"
    ):
        definition = MagicMock()
        definition.fetchone.return_value = _Row(
            view_sql=None,
            source_definition=None,
            source_id="s1",
            domain_id="default",
            table_name="orders",
            alias=None,
            class_name=None,
            unique_constraints=[],
        )
        return definition
    if "registered_tables.technical_removed" in str(stmt):
        # the saved table's own row: the save just wrote it, so the ontology question
        # (glossary.excluded_from_ontology) finds it
        own = MagicMock()
        own.fetchone.return_value = SimpleNamespace(domain_id="default", technical_removed=False)
        return own
    if (
        "registered_tables.alias" in str(stmt)
        and "retired" not in str(stmt)
        and str(stmt).lstrip().upper().startswith("SELECT")
    ):
        found = MagicMock()
        found.fetchone.return_value = SimpleNamespace(
            alias=None, table_name="orders", unique_constraints=[]
        )
        return found
    return empty


def _table_values(conn) -> dict:
    """What the table upsert wrote to registered_tables: the save writes other rows too (the
    glossary terms its columns name)."""
    from provisa.core.schema_org import registered_tables

    (written,) = [
        c.args[1] for c in conn.upsert_returning.await_args_list if c.args[0] is registered_tables
    ]
    return written


class TestRepoUpsertSerializesLive:
    @pytest.mark.asyncio
    async def test_live_persisted_as_json(self):
        from provisa.core.models import Column, LiveDeliveryConfig, LiveOutputConfig, Table
        from provisa.core.repositories import table as table_repo

        live = LiveDeliveryConfig(
            query_id="s1.orders",
            watermark_column="updated_at",
            poll_interval=15,
            strategy="poll",
            outputs=[
                LiveOutputConfig(
                    type="kafka", topic="orders", bootstrap_servers="k:9092", role="publisher"
                )
            ],
        )
        tbl = Table(
            source_id="s1",
            domain_id="default",
            schema_name="public",
            table_name="orders",
            columns=[Column(name="id", data_type="integer", visible_to=["analyst"])],
            live=live,
        )
        conn = AsyncMock()
        conn.transaction = _no_transaction  # table_repo.upsert runs as one transaction (REQ-1914)
        conn.upsert_returning = AsyncMock(return_value=1)
        _empty = MagicMock()
        _empty.fetchall.return_value = []  # no pre-existing column types to preserve
        _empty.fetchone.return_value = None  # no row: no retired table holds the name
        _empty.first.return_value = None  # no row: the table holds no Class term
        conn.execute_core = AsyncMock(side_effect=lambda stmt, *_a, **_k: _result_of(stmt, _empty))

        await table_repo.upsert(conn, tbl)

        # The JSON `live` column takes the Python dict directly (SQLAlchemy serializes per dialect) —
        # no manual json.dumps. Assert the value passed to the Core upsert.
        values = _table_values(conn)
        assert values["live"] == live.model_dump()

    @pytest.mark.asyncio
    async def test_live_none_persists_null(self):
        from provisa.core.models import Column, Table
        from provisa.core.repositories import table as table_repo

        tbl = Table(
            source_id="s1",
            domain_id="default",
            schema_name="public",
            table_name="orders",
            columns=[Column(name="id", data_type="integer", visible_to=["analyst"])],
            live=None,
        )
        conn = AsyncMock()
        conn.transaction = _no_transaction  # table_repo.upsert runs as one transaction (REQ-1914)
        conn.upsert_returning = AsyncMock(return_value=1)
        _empty = MagicMock()
        _empty.fetchall.return_value = []  # no pre-existing column types to preserve
        _empty.fetchone.return_value = None  # no row: no retired table holds the name
        _empty.first.return_value = None  # no row: the table holds no Class term
        conn.execute_core = AsyncMock(side_effect=lambda stmt, *_a, **_k: _result_of(stmt, _empty))

        await table_repo.upsert(conn, tbl)

        values = _table_values(conn)
        assert values["live"] is None


class TestAdminLiveMapping:
    def test_input_to_model_to_row_type_roundtrip(self):
        from provisa.api.admin._live_mappers import live_model_from_input
        from provisa.api.admin._row_mappers import _live_type_from_row
        from provisa.api.admin.types import LiveDeliveryConfigInput, LiveOutputConfigInput

        inp = LiveDeliveryConfigInput(
            query_id="s1.orders",
            watermark_column="updated_at",
            poll_interval=25,
            strategy="poll",
            outputs=[
                LiveOutputConfigInput(
                    type="kafka",
                    topic="orders",
                    key_column="id",
                    bootstrap_servers="k:9092",
                    role="publisher",
                )
            ],
        )
        model = live_model_from_input(inp)
        assert model is not None
        # Persisted shape → GraphQL output type
        out = _live_type_from_row(model.model_dump())
        assert out is not None
        assert out.query_id == "s1.orders"
        assert out.watermark_column == "updated_at"
        assert out.poll_interval == 25
        assert out.strategy == "poll"
        assert len(out.outputs) == 1
        assert out.outputs[0].type == "kafka"
        assert out.outputs[0].bootstrap_servers == "k:9092"
        assert out.outputs[0].role == "publisher"

    def test_none_input_and_row_map_to_none(self):
        from provisa.api.admin._live_mappers import live_model_from_input
        from provisa.api.admin._row_mappers import _live_type_from_row

        assert live_model_from_input(None) is None
        assert _live_type_from_row(None) is None


def test_a_kafka_output_naming_no_role_is_refused_by_name():
    """REQ-286: a Kafka output publishes rows governed as the role it names; one naming none is
    refused when the config is loaded, naming the output."""
    from pydantic import ValidationError

    from provisa.core.models import LiveOutputConfig

    with pytest.raises(ValidationError, match="topic 'orders' names no role"):
        LiveOutputConfig(type="kafka", topic="orders", bootstrap_servers="k:9092")
    assert LiveOutputConfig(type="sse").role is None  # an SSE output is governed per subscriber
