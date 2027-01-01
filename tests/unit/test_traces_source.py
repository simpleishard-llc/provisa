# Copyright (c) 2026 Kenneth Stott
# Canary: c3e568b9-8e38-4675-b071-aa2fe65a0ccf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The traces source (REQ-2494): its settings and push options, the collector configuration that
serves it, its spans written into its own tables and never Provisa's, and each database client
span as an external statement.

The collector and the writer themselves run in tests/integration/test_traces_source_lane.py."""

# Requirements: REQ-2494

from __future__ import annotations

import io
import json
from datetime import datetime
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from provisa.traces import (
    OBJECT_PREFIX,
    SOURCE_ATTRIBUTE,
    component_suffix,
    iceberg_schema,
    source_key,
)
from provisa.traces.collector import (
    EXPORTER,
    REDACTED,
    collector_config,
    drop_conditions,
    ottl_string,
    render,
)
from provisa.traces.settings import (
    InvalidTracesSource,
    PushOptions,
    SpanFilter,
    TracesSettings,
    settings_of,
)
from provisa.traces.statements import NO_TEXT, UNPARSED, extract
from tests.helpers import RendersTrees

_TOKEN = "t" * 32
_WRITER = "http://otlp2parquet-traces:4318"


def _source(source_id="orders", org="acme", grpc=4401, http=4402, token=_TOKEN, **options):
    return TracesSettings(
        org_id=org,
        source_id=source_id,
        token=token,
        grpc_port=grpc,
        http_port=http,
        options=PushOptions.model_validate(options),
    )


class TestSettings:
    def test_a_mapping_is_read_with_its_push_options(self):
        s = settings_of(
            "acme",
            "orders",
            {
                "token": _TOKEN,
                "grpc_port": 4401,
                "http_port": 4402,
                "options": {
                    "filters": [{"action": "drop", "field": "span_name", "value": "health"}],
                    "sampling": {"head_percentage": 25},
                    "batch": {"max_rows": 500, "max_age_ms": 2000},
                },
            },
        )
        assert s.options.filters[0].value == "health"
        assert s.options.sampling.head_percentage == 25
        assert s.options.batch.max_rows == 500

    def test_an_unknown_setting_is_refused_by_name(self):
        with pytest.raises(InvalidTracesSource, match="no setting glob"):
            settings_of("acme", "orders", {"glob": "/x", "token": _TOKEN})

    @pytest.mark.parametrize(
        "token", ["short", "has space " * 4, "${env:PROVISA_OTEL_S3_SECRET_KEY}"]
    )
    def test_a_token_the_collector_could_misread_is_refused(self, token):
        with pytest.raises(InvalidTracesSource, match="token"):
            settings_of("acme", "orders", {"token": token, "grpc_port": 4401, "http_port": 4402})

    def test_one_port_for_both_endpoints_is_refused(self):
        with pytest.raises(InvalidTracesSource, match="two ports"):
            settings_of("acme", "orders", {"token": _TOKEN, "grpc_port": 4401, "http_port": 4401})

    @pytest.mark.parametrize(
        "given, said",
        [
            ({"action": "keep", "field": "attribute", "value": "x"}, "names its attribute"),
            ({"action": "keep", "field": "kind", "value": "SIDEWAYS"}, "span kind"),
            ({"action": "keep", "field": "status", "value": "FINE"}, "span status"),
            ({"action": "drop", "field": "kind", "op": "matches", "value": "SERVER"}, "equals"),
        ],
    )
    def test_a_filter_that_is_not_one_is_refused(self, given, said):
        with pytest.raises(ValueError, match=said):
            SpanFilter.model_validate(given)

    @pytest.mark.parametrize(
        "options, said",
        [
            ({"sampling": {"tail": [{"kind": "latency"}]}}, "threshold_ms"),
            ({"sampling": {"tail": [{"kind": "attribute", "key": "k"}]}}, "key and values"),
            ({"sampling": {"decision_wait_s": 5}}, "no policy"),
            ({"sampling": {"head_percentage": 0}}, "greater than 0"),
            ({"attributes": [{"action": "add", "key": "k"}]}, "give the value"),
            ({"attributes": [{"action": "redact", "key": "k", "value": "v"}]}, "give none"),
            ({"resource_detection": {"detectors": []}}, "at least 1"),
        ],
    )
    def test_push_options_that_are_not_options_are_refused(self, options, said):
        with pytest.raises(ValueError, match=said):
            PushOptions.model_validate(options)


class TestNames:
    def test_two_organisations_sources_of_one_id_take_two_schemas(self):
        assert iceberg_schema("acme", "orders") != iceberg_schema("globex", "orders")

    def test_ids_that_differ_only_in_punctuation_take_two_schemas(self):
        assert iceberg_schema("acme", "a-b") != iceberg_schema("acme", "a_b")

    def test_a_schema_is_no_schema_of_provisas_own_traces(self):
        assert iceberg_schema("acme", "signals") != "signals"
        assert iceberg_schema("acme", "orders").startswith("traces_orders_")

    def test_a_source_has_a_key(self):
        assert source_key("acme", "orders") == "acme/orders"
        with pytest.raises(ValueError):
            source_key("", "orders")


class TestCollectorConfig:
    def test_each_source_has_its_own_receiver_admitting_only_its_token(self):
        a, b = (
            _source("a", grpc=4401, http=4402),
            _source("b", grpc=4403, http=4404, token="u" * 32),
        )
        config = collector_config([a, b], _WRITER)
        sa, sb = component_suffix("acme", "a"), component_suffix("acme", "b")
        assert config["extensions"][f"bearertokenauth/{sa}"] == {"token": "t" * 32}
        assert config["extensions"][f"bearertokenauth/{sb}"] == {"token": "u" * 32}
        grpc = config["receivers"][f"otlp/{sa}"]["protocols"]["grpc"]
        http = config["receivers"][f"otlp/{sa}"]["protocols"]["http"]
        assert grpc == {
            "endpoint": "0.0.0.0:4401",
            "auth": {"authenticator": f"bearertokenauth/{sa}"},
        }
        assert http == {
            "endpoint": "0.0.0.0:4402",
            "auth": {"authenticator": f"bearertokenauth/{sa}"},
        }
        assert config["service"]["extensions"] == [f"bearertokenauth/{sa}", f"bearertokenauth/{sb}"]

    def test_a_source_receives_spans_only(self):
        config = collector_config([_source()], _WRITER)
        assert set(config["service"]["pipelines"]) == {
            f"traces/{component_suffix('acme', 'orders')}"
        }

    def test_a_receiver_feeds_its_own_sources_pipeline_only(self):
        a, b = _source("a", grpc=4401, http=4402), _source("b", grpc=4403, http=4404)
        pipelines = collector_config([a, b], _WRITER)["service"]["pipelines"]
        for src in ("a", "b"):
            s = component_suffix("acme", src)
            assert pipelines[f"traces/{s}"]["receivers"] == [f"otlp/{s}"]
            assert pipelines[f"traces/{s}"]["exporters"] == [EXPORTER]

    def test_the_writer_is_the_traces_sources_own(self):
        config = collector_config([_source()], _WRITER)
        assert config["exporters"] == {EXPORTER: {"endpoint": _WRITER, "tls": {"insecure": True}}}

    def test_the_source_key_is_set_after_every_option_and_before_the_batch(self):
        s = component_suffix("acme", "orders")
        config = collector_config(
            [
                _source(
                    filters=[{"action": "drop", "field": "span_name", "value": "x"}],
                    sampling={"head_percentage": 50, "tail": [{"kind": "error"}]},
                    attributes=[{"action": "delete", "key": SOURCE_ATTRIBUTE}],
                    resource_detection={"detectors": ["env"]},
                    group_by_service=True,
                )
            ],
            _WRITER,
        )
        chain = config["service"]["pipelines"][f"traces/{s}"]["processors"]
        assert chain == [
            f"resourcedetection/{s}",
            f"filter/{s}",
            f"probabilistic_sampler/{s}",
            f"tail_sampling/{s}",
            f"attributes/{s}",
            f"groupbyattrs/{s}",
            f"resource/{s}",
            f"batch/{s}",
        ]
        assert config["processors"][f"resource/{s}"] == {
            "attributes": [{"key": SOURCE_ATTRIBUTE, "value": "acme/orders", "action": "upsert"}]
        }

    def test_two_sources_on_one_port_are_refused_naming_both(self):
        with pytest.raises(ValueError, match="acme/a and acme/b both take port 4402"):
            collector_config(
                [_source("a", grpc=4401, http=4402), _source("b", grpc=4402, http=4403)], _WRITER
            )

    def test_with_no_source_nothing_is_received(self):
        config = collector_config([], _WRITER)
        assert config["receivers"] == {"nop": {}}
        assert config["service"]["pipelines"] == {
            "traces/none": {"receivers": ["nop"], "exporters": ["nop"]}
        }

    def test_the_rendered_file_is_the_configuration(self):
        assert yaml.safe_load(render([_source()], _WRITER)) == collector_config(
            [_source()], _WRITER
        )


class TestFilters:
    def test_each_field_is_its_ottl_condition(self):
        def one(**f):
            return drop_conditions([SpanFilter(action="drop", **f)])[0]

        assert one(field="service", value="web") == '(resource.attributes["service.name"] == "web")'
        assert one(field="span_name", op="not_equals", value="GET /") == '(name != "GET /")'
        assert one(field="span_name", op="matches", value="^health") == '(IsMatch(name, "^health"))'
        assert one(field="kind", value="server") == "(kind == SPAN_KIND_SERVER)"
        assert one(field="status", value="error") == "(status.code == STATUS_CODE_ERROR)"
        assert one(field="attribute", key="http.route", value="/x") == (
            '(attributes["http.route"] == "/x")'
        )
        assert one(field="condition", value='attributes["a"] == 1') == '(attributes["a"] == 1)'

    def test_the_keep_filters_together_drop_what_none_keeps(self):
        conditions = drop_conditions(
            [
                SpanFilter(action="keep", field="service", value="web"),
                SpanFilter(action="keep", field="service", value="api"),
                SpanFilter(action="drop", field="span_name", value="health"),
            ]
        )
        assert conditions == [
            '(name == "health")',
            'not ((resource.attributes["service.name"] == "web") or '
            '(resource.attributes["service.name"] == "api"))',
        ]

    def test_a_quote_in_a_value_stays_inside_its_ottl_string(self):
        assert ottl_string('a"b\\c') == '"a\\"b\\\\c"'

    def test_a_reference_in_steward_text_is_never_expanded_by_the_collector(self):
        config = collector_config(
            [
                _source(
                    filters=[
                        {
                            "action": "drop",
                            "field": "span_name",
                            "value": "${env:AWS_SECRET_ACCESS_KEY}",
                        }
                    ],
                    attributes=[{"action": "add", "key": "k", "value": "$HOME"}],
                )
            ],
            _WRITER,
        )
        s = component_suffix("acme", "orders")
        assert config["processors"][f"filter/{s}"]["traces"]["span"] == [
            '(name == "$${env:AWS_SECRET_ACCESS_KEY}")'
        ]
        assert config["processors"][f"attributes/{s}"]["actions"] == [
            {"key": "k", "action": "insert", "value": "$$HOME"}
        ]


class TestPushOptionsAsProcessors:
    def _processors(self, **options):
        return collector_config([_source(**options)], _WRITER)["processors"]

    def test_sampling(self):
        s = component_suffix("acme", "orders")
        p = self._processors(
            sampling={
                "head_percentage": 10,
                "tail": [
                    {"kind": "error"},
                    {"kind": "latency", "threshold_ms": 500},
                    {"kind": "attribute", "key": "tenant", "values": ["gold"]},
                ],
                "decision_wait_s": 5,
            }
        )
        assert p[f"probabilistic_sampler/{s}"] == {"sampling_percentage": 10}
        assert p[f"tail_sampling/{s}"] == {
            "policies": [
                {
                    "name": "error-0",
                    "type": "status_code",
                    "status_code": {"status_codes": ["ERROR"]},
                },
                {"name": "latency-1", "type": "latency", "latency": {"threshold_ms": 500}},
                {
                    "name": "attribute-2",
                    "type": "string_attribute",
                    "string_attribute": {"key": "tenant", "values": ["gold"]},
                },
            ],
            "decision_wait": "5s",
        }

    def test_attributes(self):
        s = component_suffix("acme", "orders")
        p = self._processors(
            attributes=[
                {"action": "add", "key": "env", "value": "prod"},
                {"action": "update", "key": "region", "value": "eu"},
                {"action": "delete", "key": "http.request.header.cookie"},
                {"action": "hash", "key": "user.email"},
                {"action": "redact", "key": "db.password"},
            ]
        )
        assert p[f"attributes/{s}"]["actions"] == [
            {"key": "env", "action": "insert", "value": "prod"},
            {"key": "region", "action": "update", "value": "eu"},
            {"key": "http.request.header.cookie", "action": "delete"},
            {"key": "user.email", "action": "hash"},
            {"key": "db.password", "action": "update", "value": REDACTED},
        ]

    def test_resource_detection_and_grouping_by_service(self):
        s = component_suffix("acme", "orders")
        p = self._processors(
            resource_detection={"detectors": ["env", "system"], "override": True},
            group_by_service=True,
        )
        assert p[f"resourcedetection/{s}"] == {"detectors": ["env", "system"], "override": True}
        assert p[f"groupbyattrs/{s}"] == {"keys": ["service.name"]}

    def test_batching(self):
        s = component_suffix("acme", "orders")
        p = self._processors(batch={"max_rows": 1000, "max_age_ms": 250})
        assert p[f"batch/{s}"] == {
            "send_batch_size": 1000,
            "send_batch_max_size": 1000,
            "timeout": "250ms",
        }

    def test_no_option_adds_no_processor(self):
        s = component_suffix("acme", "orders")
        assert set(self._processors()) == {f"resource/{s}", f"batch/{s}"}


def _span(**over):
    row = {
        "timestamp": datetime(2026, 12, 26, 10, 0, 0),
        "end_timestamp": 1798279200500,
        "duration": 12_500_000,
        "trace_id": "0af7651916cd43dd8448eb211c80319c",
        "span_id": "b7ad6b7169203331",
        "parent_span_id": "",
        "trace_state": "",
        "service_name": "checkout",
        "service_namespace": None,
        "service_instance_id": None,
        "span_name": "SELECT shop",
        "span_kind": 3,
        "status_code": 0,
        "status_message": None,
        "resource_attributes": json.dumps(
            {"service.name": "checkout", SOURCE_ATTRIBUTE: "acme/orders"}
        ),
        "scope_name": "opentelemetry.instrumentation.psycopg",
        "scope_version": None,
        "scope_attributes": None,
        "span_attributes": json.dumps(
            {
                "db.system": "postgresql",
                "db.namespace": "shop",
                "server.address": "db.internal",
                "db.query.text": (
                    "/* app */ SELECT o.id, c.name FROM orders o JOIN customers c "
                    "ON o.customer_id = c.id WHERE o.total > 100 AND c.email = 'a@b.c'"
                ),
            }
        ),
        "events_json": None,
        "links_json": None,
        "dropped_attributes_count": 0,
        "dropped_events_count": 0,
        "dropped_links_count": 0,
        "flags": 1,
    }
    row.update(over)
    return row


class TestStatements:
    def test_a_database_client_span_is_a_statement_without_its_literals(self):
        found = extract(_span(), b"k")
        assert found is not None
        st = found.statement
        assert (st.db_system, st.database_name, st.server_address, st.dialect) == (
            "postgresql",
            "shop",
            "db.internal",
            "postgres",
        )
        assert "100" not in st.statement_text and "a@b.c" not in st.statement_text
        assert "app" not in st.statement_text
        assert st.client_application == "checkout"
        assert st.duration_ms == 12.5
        assert (st.outcome, st.resolution, st.resolution_reason) == ("succeeded", "resolved", None)
        assert st.statement_id == "b7ad6b7169203331"

    def test_runs_that_differ_only_in_literals_share_a_hash(self):
        def text(n):
            return json.dumps(
                {"db.system": "postgresql", "db.statement": f"SELECT * FROM orders WHERE id = {n}"}
            )

        a = extract(_span(span_attributes=text(1)), b"k")
        b = extract(_span(span_attributes=text(2)), b"k")
        assert a is not None and b is not None
        assert a.statement.statement_hash == b.statement.statement_hash

    def test_its_objects_and_joins(self):
        found = extract(_span(), b"k")
        assert found is not None
        assert {(o.object_name, o.action) for o in found.objects} == {
            ("orders", "read"),
            ("customers", "read"),
        }
        assert [
            (j.left_table, j.left_column, j.right_table, j.right_column) for j in found.joins
        ] == [("orders", "customer_id", "customers", "id")]

    def test_a_write_names_what_it_writes_and_a_cte_is_no_object(self):
        attrs = json.dumps(
            {
                "db.system": "postgresql",
                "db.query.text": (
                    "WITH recent AS (SELECT * FROM orders) "
                    "INSERT INTO archive.orders_old SELECT * FROM recent"
                ),
            }
        )
        found = extract(_span(span_attributes=attrs), b"k")
        assert found is not None
        assert {(o.object_name, o.schema_name, o.action) for o in found.objects} == {
            ("orders_old", "archive", "written"),
            ("orders", None, "read"),
        }

    def test_an_unparsable_statement_is_kept_unresolved_with_a_keyed_hash(self):
        attrs = json.dumps({"db.system": "postgresql", "db.statement": "SELEC secret FROM ((("})
        a = extract(_span(span_attributes=attrs), b"key-a")
        b = extract(_span(span_attributes=attrs), b"key-b")
        assert a is not None and b is not None
        assert a.statement.statement_text == UNPARSED
        assert a.statement.resolution == "unresolved"
        assert a.statement.resolution_reason
        assert a.statement.statement_hash != b.statement.statement_hash
        assert a.objects == ()

    @pytest.mark.parametrize(
        "system, text",
        [
            ("postgresql", "ALTER USER bob PASSWORD 'hunter2'"),
            ("postgresql", "CREATE USER x WITH PASSWORD 'hunter2'"),
            ("mysql", "GRANT SELECT ON t TO u IDENTIFIED BY 'hunter2'"),
            ("postgresql", "SELECT x'4855', N'hunter2', $$hunter2$$, E'hunter2', B'0101'"),
            ("postgresql", "SELECT * FROM t WHERE a = U&'hunter2'"),
            ("postgresql", "SELECT 'hunter2'::text"),
            ("mysql", "SET password = 'hunter2'"),
        ],
    )
    def test_no_value_of_a_statement_survives_in_its_text(self, system, text):
        attrs = json.dumps({"db.system": system, "db.statement": text})
        found = extract(_span(span_attributes=attrs), b"k")
        assert found is not None
        assert "hunter2" not in found.statement.statement_text
        assert "4855" not in found.statement.statement_text
        assert "'" not in found.statement.statement_text

    def test_a_statement_sqlglot_keeps_as_a_raw_command_is_unparsed(self):
        attrs = json.dumps(
            {"db.system": "postgresql", "db.statement": "ALTER USER bob PASSWORD 'x'"}
        )
        found = extract(_span(span_attributes=attrs), b"k")
        assert found is not None
        assert (found.statement.statement_text, found.statement.resolution) == (
            UNPARSED,
            "unresolved",
        )

    def test_a_span_with_no_text_gives_the_table_it_names_and_nothing_more(self):
        attrs = json.dumps({"db.system": "mongodb", "db.collection.name": "carts"})
        found = extract(_span(span_attributes=attrs), b"k")
        assert found is not None
        assert found.statement.statement_text == NO_TEXT
        assert found.statement.resolution == "partial"
        assert [(o.object_name, o.action) for o in found.objects] == [("carts", "read")]
        assert found.joins == ()

    def test_a_value_the_span_does_not_carry_is_null(self):
        attrs = json.dumps({"db.system": "postgresql", "db.statement": "SELECT 1"})
        found = extract(_span(span_attributes=attrs), b"k")
        assert found is not None
        assert found.statement.database_name is None
        assert found.statement.server_address is None

    def test_a_failed_span_is_a_failed_statement(self):
        found = extract(_span(status_code=2), b"k")
        assert found is not None and found.statement.outcome == "failed"

    @pytest.mark.parametrize(
        "over",
        [
            {"span_kind": 2},
            {"span_attributes": json.dumps({"http.route": "/"})},
            {"span_attributes": None},
        ],
    )
    def test_no_other_span_is_a_statement(self, over):
        assert extract(_span(**over), b"k") is None


def _written(rows):
    """Rows as the writer's Parquet holds them (end_timestamp an epoch-ms integer)."""
    return pa.Table.from_pylist(rows)


def _read_from(rows, key="trace-sources/traces/s/a.parquet"):
    """Rows as compaction reads them: each carrying the object it was read from."""
    table = _written(rows)
    return table.append_column("_object", pa.array([key] * table.num_rows, pa.string()))


class TestSourceTables:
    def test_rows_are_split_by_the_source_the_collector_set(self):
        from provisa.traces.compact import split_by_source

        other = json.dumps({"service.name": "x", SOURCE_ATTRIBUTE: "acme/billing"})
        split = split_by_source(
            _written([_span(), _span(span_id="c1", resource_attributes=other), _span(span_id="c2")])
        )
        assert {k: t.num_rows for k, t in split.items()} == {"acme/orders": 2, "acme/billing": 1}

    def test_a_row_no_traces_pipeline_wrote_is_refused(self):
        from provisa.traces.compact import split_by_source

        with pytest.raises(ValueError, match=SOURCE_ATTRIBUTE):
            split_by_source(
                _written([_span(resource_attributes=json.dumps({"service.name": "provisa"}))])
            )

    def test_spans_events_links_and_statements(self):
        from provisa.traces.compact import source_tables

        events = json.dumps(
            [
                {"attributes": {"k": 1}, "name": "retry", "time_unix_nano": 1798279200100000000},
                {"attributes": {}, "name": "done", "time_unix_nano": 1798279200200000000},
            ]
        )
        links = json.dumps(
            [{"attributes": {}, "span_id": "aa", "trace_id": "bb", "trace_state": ""}]
        )
        tables = source_tables(
            _read_from(
                [
                    _span(events_json=events, links_json=links),
                    _span(span_id="c1", span_kind=1, span_attributes=None),
                ]
            ),
            b"k",
        )
        spans = tables["spans"]
        assert spans.num_rows == 2
        assert "events_json" not in spans.column_names and "links_json" not in spans.column_names
        assert pa.types.is_timestamp(spans.schema.field("end_timestamp").type)
        ev = tables["span_events"].to_pylist()
        assert [(e["span_id"], e["event_index"], e["name"]) for e in ev] == [
            ("b7ad6b7169203331", 0, "retry"),
            ("b7ad6b7169203331", 1, "done"),
        ]
        assert ev[0]["timestamp"] == datetime(2026, 12, 26, 10, 0, 0, 100000)
        assert [
            (r["linked_trace_id"], r["linked_span_id"]) for r in tables["span_links"].to_pylist()
        ] == [("bb", "aa")]
        assert tables["db_statements"].num_rows == 1
        assert tables["db_statement_objects"].num_rows == 2
        assert tables["db_statement_joins"].num_rows == 1
        # The objects and joins of a statement are keyed by its trace and span.
        for name in ("db_statement_objects", "db_statement_joins"):
            for row in tables[name].to_pylist():
                assert (row["trace_id"], row["statement_id"]) == (
                    "0af7651916cd43dd8448eb211c80319c",
                    "b7ad6b7169203331",
                )


class _Engine(RendersTrees):
    dialect = "trino"

    def __init__(self):
        self.statements: list[str] = []

    def execute_engine_sync(self, statement, params=None, **kw):
        sql = self.ran(statement)
        self.statements.append(sql)
        if sql.startswith("SHOW COLUMNS"):
            return SimpleNamespace(
                rows=[
                    ("_object", "varchar"),
                    ("trace_id", "varchar"),
                    ("span_id", "varchar"),
                    ("event_index", "integer"),
                    ("timestamp", "timestamp(6)"),
                    ("name", "varchar"),
                    ("attributes", "varchar"),
                    ("_date", "date"),
                ]
            )
        return SimpleNamespace(rows=[])


class TestWrittenIntoTheSourcesOwnTables:
    def test_a_table_is_written_into_the_sources_schema_never_provisas(self, monkeypatch):
        from provisa.api.app import state
        from provisa.traces.compact import EVENTS_SCHEMA, write_table

        monkeypatch.setattr(state, "otel_compact_batch_size", 100, raising=False)
        engine = _Engine()
        table = pa.Table.from_pylist(
            [
                {
                    "_object": "trace-sources/traces/s/a.parquet",
                    "trace_id": "t",
                    "span_id": "s",
                    "event_index": 0,
                    "timestamp": datetime(2026, 12, 26, 20, 46, 38, 365758),
                    "name": "e",
                    "attributes": "{}",
                }
            ],
            schema=EVENTS_SCHEMA,
        )
        schema = iceberg_schema("acme", "orders")
        write_table(engine, schema, "span_events", table, datetime(2026, 12, 26))
        assert all("signals" not in s for s in engine.statements)
        assert engine.statements[0] == f'CREATE SCHEMA IF NOT EXISTS otel."{schema}"'
        assert engine.statements[1].startswith(
            f'CREATE TABLE IF NOT EXISTS otel."{schema}"."span_events"'
        )
        assert engine.statements[2] == (
            f'DELETE FROM otel."{schema}"."span_events" '
            "WHERE \"_object\" IN ('trace-sources/traces/s/a.parquet')"
        )
        insert = engine.statements[-1]
        assert insert.startswith(f'INSERT INTO otel."{schema}"."span_events"')
        assert "'2026-12-26'" in insert
        # Trino's CAST to TIMESTAMP refuses ISO text with a T between date and time.
        assert "'2026-12-26 20:46:38.365758'" in insert
        assert "2026-12-26T" not in insert


class _S3:
    """An object store holding Parquet objects, listing by prefix as S3 does."""

    def __init__(self, objects):
        self.objects = dict(objects)
        self.listed: list[str] = []

    def get_paginator(self, _name):
        store = self

        class _P:
            def paginate(self, Bucket, Prefix):
                store.listed.append(Prefix)
                keys = [k for k in store.objects if k.startswith(Prefix)]
                if not keys:
                    return [{}]
                return [{"Contents": [{"Key": k} for k in keys]}]

        return _P()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            del self.objects[o["Key"]]
        return {}


def _parquet(rows):
    out = io.BytesIO()
    pq.write_table(_written(rows), out)
    return out.getvalue()


class TestCompaction:
    def test_only_the_traces_sources_objects_are_read_and_only_registered_sources_written(
        self, monkeypatch
    ):
        from provisa.traces import compact

        written: list[tuple[str, str, int]] = []
        monkeypatch.setattr(
            compact,
            "write_table",
            lambda engine, schema, name, table, day: written.append((schema, name, table.num_rows)),
        )
        gone = json.dumps({SOURCE_ATTRIBUTE: "acme/deleted"})
        day = "year=2026/month=12/day=26/hour=10"
        s3 = _S3(
            {
                f"{OBJECT_PREFIX}traces/checkout/{day}/a.parquet": _parquet([_span()]),
                f"{OBJECT_PREFIX}traces/x/{day}/b.parquet": _parquet(
                    [_span(span_id="d1", resource_attributes=gone)]
                ),
                # Provisa's own lane: never listed here.
                f"traces/provisa/{day}/c.parquet": b"not read",
            }
        )
        out = compact.compact_objects(s3, "provisa-otel", object(), {"acme/orders": b"k"}, 100, 10)
        assert out == {"acme/orders": 1}
        assert s3.listed == [f"{OBJECT_PREFIX}traces/"]
        schema = iceberg_schema("acme", "orders")
        assert (schema, "spans", 1) in written
        assert (schema, "db_statements", 1) in written
        assert {w[0] for w in written} == {schema}
        assert list(s3.objects) == [f"traces/provisa/{day}/c.parquet"]

    def test_the_object_budget_is_kept(self, monkeypatch):
        from provisa.traces import compact

        monkeypatch.setattr(compact, "write_table", lambda *a: None)
        day = "year=2026/month=12/day=26/hour=10"
        s3 = _S3(
            {f"{OBJECT_PREFIX}traces/s/{day}/{i}.parquet": _parquet([_span()]) for i in range(3)}
        )
        compact.compact_objects(s3, "b", object(), {"acme/orders": b"k"}, 2, 1)
        assert len(s3.objects) == 1

    def test_a_chunk_that_cannot_be_written_keeps_its_objects_and_the_rest_carry_on(
        self, monkeypatch, caplog
    ):
        from provisa.traces import compact

        written: list[str] = []
        monkeypatch.setattr(
            compact,
            "write_table",
            lambda engine, schema, name, table, day: written.append(name),
        )
        day = "year=2026/month=12/day=26/hour=10"
        untagged = json.dumps({"service.name": "web"})
        bad = f"{OBJECT_PREFIX}traces/a/{day}/1.parquet"
        good = f"{OBJECT_PREFIX}traces/b/{day}/2.parquet"
        s3 = _S3(
            {
                bad: _parquet([_span(resource_attributes=untagged)]),
                good: _parquet([_span()]),
            }
        )
        with caplog.at_level("ERROR"):
            out = compact.compact_objects(s3, "b", object(), {"acme/orders": b"k"}, 10, 1)
        assert out == {"acme/orders": 1}
        assert list(s3.objects) == [bad]
        assert bad in caplog.text and "kept for a later run" in caplog.text
        assert "spans" in written

    def test_each_row_carries_the_object_it_was_read_from(self, monkeypatch):
        from provisa.traces import compact

        seen: dict[str, set[str]] = {}
        monkeypatch.setattr(
            compact,
            "write_table",
            lambda engine, schema, name, table, day: seen.setdefault(name, set()).update(
                table.column("_object").to_pylist()
            ),
        )
        day = "year=2026/month=12/day=26/hour=10"
        key = f"{OBJECT_PREFIX}traces/s/{day}/1.parquet"
        compact.compact_objects(
            _S3({key: _parquet([_span()])}), "b", object(), {"acme/orders": b"k"}, 10, 10
        )
        assert seen == {
            "spans": {key},
            "span_events": set(),
            "span_links": set(),
            "db_statements": {key},
            "db_statement_objects": {key},
            "db_statement_joins": {key},
        }


class TestDescriptor:
    def test_the_type_is_declared_by_its_package(self):
        from provisa.core.source_type_descriptor import descriptor

        d = descriptor("traces")
        assert d.engine_only and d.live_only
        assert not d.materialize_only and not d.adapter_fetch

    def test_a_traces_source_is_never_replicated(self):
        from provisa.federation.replica_routing import owns_replica

        assert not owns_replica(SimpleNamespace(type="traces"))
