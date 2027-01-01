# Copyright (c) 2026 Kenneth Stott
# Canary: cddf2e40-6dfa-48b5-bd3c-8fc70207f283
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for DebeziumNotificationProvider (REQ-261)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from provisa.subscriptions.debezium_provider import DebeziumNotificationProvider
from provisa.subscriptions.registry import get_provider


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _provider(**kwargs) -> DebeziumNotificationProvider:
    defaults = dict(
        bootstrap_servers="localhost:9092",
        topic_prefix="dbserver1",
        database="mydb",
        consumer_group_id="test-group",
    )
    defaults.update(kwargs)
    return DebeziumNotificationProvider(**defaults)


def _make_msg(value_dict: dict | None, ts_ms: int | None = None) -> MagicMock:
    """Create a mock Kafka message."""
    msg = MagicMock()
    if value_dict is None:
        msg.value = None
    else:
        if ts_ms is not None:
            value_dict.setdefault("payload", value_dict).get("ts_ms")  # no-op
            if "payload" not in value_dict:
                value_dict["ts_ms"] = ts_ms
            else:
                value_dict["payload"]["ts_ms"] = ts_ms
        msg.value = json.dumps(value_dict).encode()
    return msg


def _envelope(
    op: str, after: dict | None = None, before: dict | None = None, ts_ms: int | None = None
) -> dict:
    """Build a Debezium bare-envelope dict."""
    payload: dict = {"op": op}
    if after is not None:
        payload["after"] = after
    if before is not None:
        payload["before"] = before
    if ts_ms is not None:
        payload["ts_ms"] = ts_ms
    return payload


class FakeKafkaConsumer:
    """Async-iterable fake Kafka consumer."""

    def __init__(self, messages: list):
        self._messages = list(messages)
        self._started = False

    async def start(self):
        self._started = True

    async def stop(self):
        self._started = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


def _make_aiokafka_module(messages: list) -> MagicMock:
    consumer = FakeKafkaConsumer(messages)
    fake_module = MagicMock()
    fake_module.AIOKafkaConsumer = lambda *a, **kw: consumer
    return fake_module, consumer


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestTopicName:
    def test_topic_name_postgresql_uses_schema(self):
        """For PostgreSQL, topic uses pg_schema (not database) in path."""
        provider = _provider(topic_prefix="myprefix", database="salesdb", source_type="postgresql")
        topic = provider._build_topic("orders")
        assert topic == "myprefix.public.orders"

    def test_topic_name_postgresql_custom_schema(self):
        """pg_schema parameter overrides the default 'public' schema segment."""
        provider = _provider(
            topic_prefix="myprefix",
            database="salesdb",
            source_type="postgresql",
            pg_schema="myschema",
        )
        assert provider._build_topic("orders") == "myprefix.myschema.orders"

    def test_topic_name_mysql_uses_database(self):
        """For non-PostgreSQL sources, topic uses database name in path."""
        provider = _provider(topic_prefix="dbserver1", database="mydb", source_type="mysql")
        assert provider._build_topic("customers") == "dbserver1.mydb.customers"

    def test_topic_name_different_table(self):
        """Topic name for a different table."""
        provider = _provider(topic_prefix="dbserver1", database="mydb", source_type="mysql")
        assert provider._build_topic("customers") == "dbserver1.mydb.customers"


class TestExtractEvent:
    def test_op_create_yields_insert(self):
        """op='c' maps to operation='insert'."""
        provider = _provider()
        envelope = _envelope("c", after={"id": 1, "name": "Alice"})
        event = provider._extract_event(envelope, "users")
        assert event is not None
        assert event.operation == "insert"
        assert event.table == "users"
        assert event.row == {"id": 1, "name": "Alice"}

    def test_op_update_yields_update(self):
        """op='u' maps to operation='update'."""
        provider = _provider()
        envelope = _envelope("u", after={"id": 1, "name": "Bob"})
        event = provider._extract_event(envelope, "users")
        assert event is not None
        assert event.operation == "update"
        assert event.row == {"id": 1, "name": "Bob"}

    def test_op_delete_yields_delete(self):
        """op='d' maps to operation='delete' using 'before' row."""
        provider = _provider()
        envelope = _envelope("d", before={"id": 1, "name": "Alice"})
        event = provider._extract_event(envelope, "users")
        assert event is not None
        assert event.operation == "delete"
        assert event.row == {"id": 1, "name": "Alice"}

    def test_op_snapshot_yields_insert(self):
        """op='r' (snapshot read) maps to operation='insert'."""
        provider = _provider()
        envelope = _envelope("r", after={"id": 5})
        event = provider._extract_event(envelope, "orders")
        assert event is not None
        assert event.operation == "insert"

    def test_watermark_from_ts_ms(self):
        """ts_ms field in envelope is used to set event timestamp."""
        provider = _provider()
        ts_ms = 1_700_000_000_000  # some epoch in ms
        envelope = _envelope("c", after={"id": 1}, ts_ms=ts_ms)
        event = provider._extract_event(envelope, "orders")
        assert event is not None
        expected_ts = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
        assert event.timestamp == expected_ts

    def test_unknown_op_returns_none(self):
        """Unknown op codes (heartbeat etc.) return None."""
        provider = _provider()
        envelope = {"op": "x", "after": {"id": 1}}
        event = provider._extract_event(envelope, "orders")
        assert event is None

    def test_payload_key_unwrapped(self):
        """Debezium JSON converter wraps payload — must be unwrapped."""
        provider = _provider()
        envelope = {"payload": {"op": "c", "after": {"id": 99}}}
        event = provider._extract_event(envelope, "orders")
        assert event is not None
        assert event.operation == "insert"
        assert event.row == {"id": 99}


class TestParseJsonMessage:
    def test_invalid_json_returns_none(self):
        """Invalid JSON returns None, no exception raised."""
        provider = _provider()
        result = provider._parse_json_message(b"not-valid-json{{{")
        assert result is None

    def test_valid_json_returns_dict(self):
        provider = _provider()
        data = {"op": "c", "after": {"id": 1}}
        result = provider._parse_json_message(json.dumps(data).encode())
        assert result == data


class TestWatchAsync:
    @pytest.mark.asyncio
    async def test_invalid_json_skipped(self):
        """Invalid JSON messages are skipped without raising an exception."""
        valid_envelope = _envelope("c", after={"id": 1})
        messages = [
            MagicMock(value=b"invalid-json"),
            MagicMock(value=json.dumps(valid_envelope).encode()),
        ]
        fake_module, _ = _make_aiokafka_module(messages)

        provider = _provider()
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            events = []
            async for ev in provider.watch("orders"):
                events.append(ev)

        # Only the valid event should come through
        assert len(events) == 1
        assert events[0].operation == "insert"

    @pytest.mark.asyncio
    async def test_schema_change_event_skipped(self):
        """Envelopes with 'ddlType' key are silently skipped."""
        schema_change = {"ddlType": "CREATE_TABLE", "source": {}}
        valid_envelope = _envelope("u", after={"id": 2})
        messages = [
            MagicMock(value=json.dumps(schema_change).encode()),
            MagicMock(value=json.dumps(valid_envelope).encode()),
        ]
        fake_module, _ = _make_aiokafka_module(messages)

        provider = _provider()
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            events = []
            async for ev in provider.watch("orders"):
                events.append(ev)

        assert len(events) == 1
        assert events[0].operation == "update"

    @pytest.mark.asyncio
    async def test_tombstone_yields_delete(self):
        """msg.value=None (tombstone) yields a delete event."""
        tombstone = MagicMock()
        tombstone.value = None
        fake_module, _ = _make_aiokafka_module([tombstone])

        provider = _provider()
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            events = []
            async for ev in provider.watch("orders"):
                events.append(ev)

        assert len(events) == 1
        assert events[0].operation == "delete"
        assert events[0].table == "orders"

    @pytest.mark.asyncio
    async def test_op_create_watch_end_to_end(self):
        """Full watch() path: insert message produces ChangeEvent."""
        envelope = _envelope("c", after={"id": 10, "val": "x"})
        messages = [MagicMock(value=json.dumps(envelope).encode())]
        fake_module, _ = _make_aiokafka_module(messages)

        provider = _provider()
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            events = []
            async for ev in provider.watch("orders"):
                events.append(ev)

        assert len(events) == 1
        assert events[0].operation == "insert"
        assert events[0].row == {"id": 10, "val": "x"}


class TestRegistry:
    def test_get_provider_debezium_type(self):
        """get_provider('debezium', config) returns DebeziumNotificationProvider."""
        config = {
            "bootstrap_servers": "localhost:9092",
            "topic_prefix": "dbserver1",
            "database": "mydb",
        }
        provider = get_provider("debezium", config)
        assert isinstance(provider, DebeziumNotificationProvider)

    def test_get_provider_debezium_passes_config(self):
        """get_provider passes topic_prefix and database correctly."""
        config = {
            "bootstrap_servers": "kafka:9092",
            "topic_prefix": "cdc",
            "database": "salesdb",
            "consumer_group_id": "my-group",
        }
        provider = get_provider("debezium", config)
        assert provider._topic_prefix == "cdc"
        assert provider._database == "salesdb"
        assert provider._consumer_group_id == "my-group"


# ---------------------------------------------------------------------------
# Avro topics (REQ-1951)
# ---------------------------------------------------------------------------

_ENVELOPE = {
    "type": "record",
    "name": "Envelope",
    "fields": [
        {
            "name": "before",
            "type": [
                "null",
                {
                    "type": "record",
                    "name": "Value",
                    "fields": [{"name": "id", "type": "int"}, {"name": "name", "type": "string"}],
                },
            ],
            "default": None,
        },
        {"name": "after", "type": ["null", "Value"], "default": None},
        {"name": "op", "type": "string"},
        {"name": "ts_ms", "type": ["null", "long"], "default": None},
    ],
}


def _avro_msg(schema_id: int, envelope: dict) -> MagicMock:
    import io
    import struct

    import fastavro

    out = io.BytesIO()
    out.write(struct.pack(">bI", 0, schema_id))
    fastavro.schemaless_writer(out, fastavro.parse_schema(_ENVELOPE), envelope)
    msg = MagicMock()
    msg.value = out.getvalue()
    return msg


class _FakeRegistry:
    """Stands in for the source's registry: the schema by id, as the registry would parse it."""

    def __init__(self, _settings=None) -> None:
        self.reached = self.closed = False

    async def reach(self) -> None:
        self.reached = True

    async def decode(self, raw: bytes):
        import io

        import fastavro

        return fastavro.schemaless_reader(io.BytesIO(raw[5:]), fastavro.parse_schema(_ENVELOPE))

    async def close(self) -> None:
        self.closed = True


class TestAvroTopics:
    async def test_avro_inserts_updates_and_deletes_arrive_as_the_right_rows(self, monkeypatch):
        from provisa.kafka.avro_registry import RegistrySettings
        from provisa.subscriptions import debezium_provider

        made: list[_FakeRegistry] = []

        def _registry(settings):
            made.append(_FakeRegistry(settings))
            return made[-1]

        monkeypatch.setattr(debezium_provider, "SchemaRegistry", _registry)
        row, changed = {"id": 1, "name": "a"}, {"id": 1, "name": "b"}
        messages = [
            _avro_msg(4, {"before": None, "after": row, "op": "c", "ts_ms": 1700000000000}),
            _avro_msg(4, {"before": row, "after": changed, "op": "u", "ts_ms": 1700000001000}),
            _avro_msg(4, {"before": changed, "after": None, "op": "d", "ts_ms": 1700000002000}),
        ]
        fake_module, _ = _make_aiokafka_module(messages)
        provider = _provider(registry=RegistrySettings(url="http://registry:8081"))
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            events = [event async for event in provider.watch("orders")]

        assert [(e.operation, e.row) for e in events] == [
            ("insert", row),
            ("update", changed),
            ("delete", changed),
        ]
        (registry,) = made
        assert registry.reached  # asked before the first message, so a dead registry is named
        assert registry.closed

    async def test_avro_on_a_source_that_names_no_registry_is_refused_by_name(self):
        """It was once read as JSON and died on the first message with "'utf-32-be' codec can't
        decode bytes". It is refused, naming the topic and what to set."""
        from provisa.kafka.avro_registry import SchemaRegistryRefusal

        row = {"id": 1, "name": "a"}
        fake_module, _ = _make_aiokafka_module(
            [_avro_msg(4, {"before": None, "after": row, "op": "c", "ts_ms": None})]
        )
        provider = _provider(source_type="mysql")
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            with pytest.raises(SchemaRegistryRefusal) as refused:
                _ = [event async for event in provider.watch("orders")]
        assert refused.value.code == "subscribe.avro_topic_without_registry"
        assert refused.value.params == {"topic": "dbserver1.mydb.orders"}

    async def test_json_on_a_source_that_names_a_registry_is_still_read_as_json(self, monkeypatch):
        """The message says which it is: a registry on the source does not make a JSON topic
        Avro."""
        from provisa.kafka.avro_registry import RegistrySettings
        from provisa.subscriptions import debezium_provider

        monkeypatch.setattr(debezium_provider, "SchemaRegistry", _FakeRegistry)
        fake_module, _ = _make_aiokafka_module(
            [_make_msg({"op": "c", "before": None, "after": {"id": 9}, "ts_ms": 1700000000000})]
        )
        provider = _provider(registry=RegistrySettings(url="http://registry:8081"))
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            events = [event async for event in provider.watch("orders")]
        assert [(e.operation, e.row) for e in events] == [("insert", {"id": 9})]

    async def test_a_registry_that_refuses_at_the_start_ends_the_subscription_by_name(
        self, monkeypatch
    ):
        from provisa.kafka.avro_registry import RegistrySettings, SchemaRegistryRefusal
        from provisa.subscriptions import debezium_provider

        class _Down(_FakeRegistry):
            async def reach(self) -> None:
                raise SchemaRegistryRefusal(503, "subscribe.schema_registry_unreachable", "down")

        made: list[_Down] = []

        def _registry(settings):
            made.append(_Down(settings))
            return made[-1]

        monkeypatch.setattr(debezium_provider, "SchemaRegistry", _registry)
        fake_module, consumer = _make_aiokafka_module([])
        provider = _provider(registry=RegistrySettings(url="http://registry:8081"))
        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(sys.modules, "aiokafka", fake_module)
            with pytest.raises(SchemaRegistryRefusal):
                _ = [event async for event in provider.watch("orders")]
        assert made[0].closed
        assert not consumer._started  # no message was read
