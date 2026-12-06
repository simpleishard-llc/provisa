# Copyright (c) 2026 Kenneth Stott
# Canary: 34114dd6-5fb4-4704-a9e8-538de82a0826
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Tests for Kafka time-window and discriminator injection."""

import pytest
import sqlglot

from provisa.compiler.sql_gen import (
    CompiledQuery,
    CompilationContext,
    TableMeta,
    compiled_statement,
)
from provisa.kafka.window import (
    inject_kafka_filters,
    inject_kafka_window,
    KafkaTableConfig,
    _parse_window,
)


def _ctx(source_id="event-stream", table_name="order_events"):
    ctx = CompilationContext()
    ctx.tables["order_events"] = TableMeta(
        table_id=1,
        field_name="order_events",
        type_name="OrderEvents",
        source_id=source_id,
        catalog_name="event_stream",
        schema_name="public",
        table_name=table_name,
    )
    return ctx


def _compiled(sql="SELECT * FROM order_events"):
    # The compiler's statement: its rendering and its tree (REQ-913, compiled_statement).
    return compiled_statement(
        sqlglot.parse_one(sql, read="postgres"),
        params=[],
        root_field="order_events",
        columns=[],
        sources={"event-stream"},
    )


class TestParseWindow:
    def test_hours(self):
        assert _parse_window("1h").sql(dialect="postgres") == "INTERVAL '1 HOUR'"

    def test_minutes(self):
        assert _parse_window("30m").sql(dialect="postgres") == "INTERVAL '30 MINUTE'"

    def test_days(self):
        assert _parse_window("7d").sql(dialect="postgres") == "INTERVAL '7 DAY'"

    def test_seconds(self):
        assert _parse_window("60s").sql(dialect="postgres") == "INTERVAL '60 SECOND'"


class TestInjectKafkaFilters:
    def test_injects_window(self):
        result = inject_kafka_filters(
            _compiled(),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={"order_events": KafkaTableConfig(window="1h")},
        )
        assert "_timestamp" in result.sql
        assert "INTERVAL '1 HOUR'" in result.sql

    def test_ands_onto_existing_where(self):
        result = inject_kafka_filters(
            _compiled("SELECT * FROM order_events WHERE amount > 100"),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={"order_events": KafkaTableConfig(window="1h")},
        )
        assert "_timestamp" in result.sql
        assert "amount > 100" in result.sql

    def test_no_injection_for_non_kafka(self):
        result = inject_kafka_filters(
            _compiled(),
            _ctx(source_id="sales-pg"),
            source_types={"sales-pg": "postgresql"},
            kafka_configs={},
        )
        assert "_timestamp" not in result.sql

    def test_no_double_injection_when_client_filters(self):
        sql = "SELECT * FROM order_events WHERE \"_timestamp\" >= TIMESTAMP '2026-01-01'"
        result = inject_kafka_filters(
            _compiled(sql),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={"order_events": KafkaTableConfig(window="1h")},
        )
        assert result.sql.count("_timestamp") == 1

    def test_no_window_no_discriminator(self):
        result = inject_kafka_filters(
            _compiled(),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={},
        )
        assert result.sql == "SELECT * FROM order_events"

    def test_discriminator_only(self):
        result = inject_kafka_filters(
            _compiled(),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={
                "order_events": KafkaTableConfig(
                    window=None,
                    discriminator_field="event_type",
                    discriminator_value="OrderCreated",
                ),
            },
        )
        assert "\"event_type\" = 'OrderCreated'" in result.sql
        assert "_timestamp" not in result.sql

    def test_discriminator_and_window(self):
        result = inject_kafka_filters(
            _compiled(),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={
                "order_events": KafkaTableConfig(
                    window="2h",
                    discriminator_field="event_type",
                    discriminator_value="OrderShipped",
                ),
            },
        )
        assert "\"event_type\" = 'OrderShipped'" in result.sql
        assert "INTERVAL '2 HOUR'" in result.sql

    def test_discriminator_sql_injection_safe(self):
        result = inject_kafka_filters(
            _compiled(),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={
                "order_events": KafkaTableConfig(
                    discriminator_field="event_type",
                    discriminator_value="Order'; DROP TABLE --",
                ),
            },
        )
        assert "Order''; DROP TABLE --" in result.sql  # escaped


class TestBackwardCompat:
    def test_inject_kafka_window_legacy(self):
        result = inject_kafka_window(
            _compiled(),
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_windows={"event-stream": "1h"},
        )
        assert "_timestamp" in result.sql
        assert "INTERVAL '1 HOUR'" in result.sql


class TestTreeEdits:
    """REQ-913: the filters are tree edits; the filtered statement travels as its tree."""

    def _filtered(self, compiled):
        return inject_kafka_filters(
            compiled,
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={
                "order_events": KafkaTableConfig(
                    window="1h", discriminator_field="event_type", discriminator_value="A"
                )
            },
        )

    def test_result_carries_its_tree(self):
        result = self._filtered(_compiled())
        tree = result.statement_tree
        assert tree is not None
        assert tree.sql(dialect="postgres") == result.sql

    def test_compiler_tree_is_not_changed(self):
        compiled = _compiled()
        before = compiled.sql
        self._filtered(compiled)
        assert compiled.statement_tree is not None
        assert compiled.statement_tree.sql(dialect="postgres") == before

    def test_filters_and_into_the_select_reading_the_table(self):
        result = self._filtered(
            _compiled("SELECT x FROM (SELECT x FROM order_events WHERE amount > 1) AS s LIMIT 5")
        )
        tree = result.statement_tree
        inner = tree.find(sqlglot.exp.Subquery).this
        assert "_timestamp" in inner.args["where"].sql()
        assert "event_type" in inner.args["where"].sql()
        assert tree.args.get("where") is None
        assert result.sql.endswith("LIMIT 5")

    def test_other_fields_are_kept(self):
        compiled = _compiled()
        compiled.is_aggregate = True
        compiled.api_args = {"k": "v"}
        result = self._filtered(compiled)
        assert result.is_aggregate is True
        assert result.api_args == {"k": "v"}

    def test_statement_without_tree_is_refused(self):
        bare = CompiledQuery(
            sql="SELECT * FROM order_events",
            params=[],
            root_field="order_events",
            columns=[],
            sources={"event-stream"},
        )
        with pytest.raises(ValueError, match="carries no tree"):
            self._filtered(bare)

    def test_unchanged_statement_is_returned_as_is(self):
        compiled = _compiled()
        result = inject_kafka_filters(
            compiled,
            _ctx(),
            source_types={"event-stream": "kafka"},
            kafka_configs={"order_events": KafkaTableConfig()},
        )
        assert result is compiled
