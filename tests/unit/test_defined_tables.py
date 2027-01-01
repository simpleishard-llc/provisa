# Copyright (c) 2026 Kenneth Stott
# Canary: 7be4a1d9-02c6-4f35-9a18-5c3de8f7b264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2234: a table defined in Register tables is an entry of its source's mapping.

A Redis, Elasticsearch or Prometheus table read another way than its server names it (the keys of a
pattern, the indices of a pattern, a metric over its own range) is written to ``mapping.tables`` in
the shape the source's own reader takes, joins the list of tables, and hides none of it."""

from __future__ import annotations

import json
from collections import defaultdict
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.api.admin import discovery_schema, introspect, schema_query
from provisa.api.admin.defined_tables import DefinedTable, mapping_entry, with_entry
from provisa.api.errors import ApiError
from provisa.elasticsearch import fetch as es_fetch
from provisa.elasticsearch.source import extract_mapping_properties
from provisa.prometheus import fetch as prom_fetch
from provisa.redis import fetch as redis_fetch

SESSIONS = DefinedTable(
    name="sessions",
    key_pattern="user:*:session",
    key_column="session_key",
    value_type="hash",
    columns=[{"name": "started", "data_type": "timestamp", "path": "started_at"}],  # pyright: ignore[reportArgumentType]
)


def test_a_redis_table_is_read_by_the_pattern_key_column_and_fields_it_was_defined_with():
    mapping = with_entry({}, mapping_entry("redis", SESSIONS, live=False))
    assert redis_fetch._readable_spec(mapping, "sessions") == (
        "user:*:session",
        "session_key",
        "hash",
        {"started": "started_at"},
    )
    conn = redis_fetch.RedisConnection("h", 1)
    assert redis_fetch.prefix_columns(conn, mapping, "sessions") == [
        ("session_key", "varchar"),
        ("started", "timestamp"),
    ]


def test_an_elasticsearch_table_is_read_from_its_index_pattern_and_paths(monkeypatch):
    table = DefinedTable(
        name="requests",
        index="logs-*",
        columns=[{"name": "method", "data_type": "text", "path": "request.method"}],  # pyright: ignore[reportArgumentType]
    )
    mapping = with_entry({}, mapping_entry("elasticsearch", table, live=False))
    monkeypatch.setattr(es_fetch, "index_columns", lambda _conn, _index: [])
    index, columns = es_fetch.table_index_and_columns(
        es_fetch.ESConnection("http://h"), mapping, "requests", ["method"]
    )
    assert (index, columns) == ("logs-*", [("method", "request.method")])


def test_a_prometheus_table_names_its_metric_value_column_range_and_labels():
    table = DefinedTable(
        name="latency",
        metric="http_request_duration_seconds",
        value_column="seconds",
        default_range="24h",
        columns=[  # pyright: ignore[reportArgumentType]
            {"name": "timestamp", "data_type": "timestamp"},
            {"name": "seconds", "data_type": "double"},
            {"name": "method", "data_type": "text"},
        ],
    )
    entry = mapping_entry("prometheus", table, live=False)
    assert entry["labels_as_columns"] == ["method"]
    assert prom_fetch.table_metric(with_entry({}, entry), "latency") == (
        "http_request_duration_seconds",
        "seconds",
        "24h",
    )


def test_a_definition_replaces_the_one_of_its_name_and_keeps_the_rest_of_the_mapping():
    mapping = {"tls": True, "tables": [{"name": "a", "index": "x"}, {"name": "b", "index": "y"}]}
    assert with_entry(mapping, {"name": "a", "index": "z"}) == {
        "tls": True,
        "tables": [{"name": "b", "index": "y"}, {"name": "a", "index": "z"}],
    }


@pytest.mark.parametrize(
    ("source_type", "table", "live", "code"),
    [
        ("redis", {"key_pattern": "u:*", "key_column": " "}, False, "field_required"),
        ("elasticsearch", {}, False, "field_required"),
        # A Redis list or sorted set has no native reader; Trino's connector scans one pattern.
        (
            "redis",
            {"key_pattern": "u:*", "key_column": "k", "value_type": "list"},
            False,
            "value_type_unreadable",
        ),
        ("redis", {"key_pattern": "u:*", "key_column": "k"}, True, "key_pattern_unreadable"),
        ("prometheus", {"metric": "up"}, True, "engine_reads_live"),
        (
            "prometheus",
            {"metric": "up", "value_column": "value", "default_range": "a day"},
            False,
            "range_invalid",
        ),
    ],
)
def test_a_table_its_reader_could_not_read_is_refused_by_name(source_type, table, live, code):
    with pytest.raises(ApiError) as refused:
        mapping_entry(source_type, DefinedTable(name="t", **table), live=live)
    assert refused.value.code == f"discovery.defined_table_{code}"


@pytest.mark.parametrize(
    ("lister", "names", "module", "connection"),
    [
        ("_native_tables_redis", "list_prefixes", redis_fetch, "_redis_connection_for"),
        ("_native_tables_elasticsearch", "list_indices", es_fetch, "_es_connection_for"),
        ("_native_tables_prometheus", "list_metrics", prom_fetch, "_prometheus_connection_for"),
    ],
)
async def test_a_defined_table_joins_the_list_and_hides_none_of_it(
    monkeypatch, lister, names, module, connection
):
    row = {"id": "s", "mapping": {"tables": [{"name": "mine"}, {"name": "live_b"}]}}
    monkeypatch.setattr(introspect, "_es_source_row", AsyncMock(return_value=row))
    monkeypatch.setattr(introspect, connection, lambda _row, _state: None)
    monkeypatch.setattr(module, names, lambda _conn: ["live_a", "live_b"])
    listed = await getattr(introspect, lister)("s", "default", MagicMock(), MagicMock())
    assert [t.name for t in listed] == ["mine", "live_b", "live_a"]


def _index(**fields):
    return {"mappings": {"properties": fields}}


def test_an_index_pattern_has_the_fields_of_every_index_it_covers():
    answer = {
        "logs-1": _index(at={"type": "date"}, req={"properties": {"method": {"type": "keyword"}}}),
        "logs-2": _index(host={"type": "ip"}, req={"properties": {"size": {"type": "long"}}}),
        "logs-3": {"mappings": {}},
    }
    merged = extract_mapping_properties(answer, "logs-*")
    assert set(merged) == {"at", "req", "host"}
    assert set(merged["req"]["properties"]) == {"method", "size"}


def test_a_field_two_indices_of_a_pattern_type_differently_is_refused_by_name():
    answer = {"l-1": _index(n={"type": "long"}), "l-2": _index(n={"type": "date"})}
    with pytest.raises(ValueError, match="'n' is 'long' in one index and 'date' in another"):
        extract_mapping_properties(answer, "l-*")


def _served(monkeypatch, *, registered: list[str]):
    """The route over a stored Redis source, and what it saved."""
    from provisa.api import source_commands
    from provisa.api.app import state
    from provisa.core.repositories import source as source_repo

    row = {"id": "cache", "type": "redis", "mapping": {"db": 2}}
    conn = MagicMock()
    conn.execute_core = AsyncMock(
        return_value=SimpleNamespace(
            fetchall=lambda: [SimpleNamespace(table_name=n) for n in registered]
        )
    )

    @asynccontextmanager
    async def acquire():
        yield conn

    saved = AsyncMock()
    monkeypatch.setattr(state, "model_db", SimpleNamespace(acquire=acquire), raising=False)
    monkeypatch.setattr(source_repo, "get", AsyncMock(return_value=row))
    monkeypatch.setattr(schema_query, "_engine_reaches_live", lambda _state, _type: False)
    monkeypatch.setattr(source_commands, "save_mapping", saved)
    asked = MagicMock()
    monkeypatch.setattr(discovery_schema, "require_capability_request", asked)
    return saved, asked


async def test_defining_a_table_saves_the_source_with_the_entry_added(monkeypatch):
    saved, asked = _served(monkeypatch, registered=[])
    request = MagicMock()
    answer = await discovery_schema.define_source_table(request, "cache", SESSIONS)
    assert answer == {"source_id": "cache", "table": "sessions"}
    asked.assert_called_once_with(request, "source_registration")
    mapping = saved.await_args.args[2]
    assert mapping["db"] == 2
    assert [t["name"] for t in mapping["tables"]] == ["sessions"]


async def test_a_registered_table_is_not_defined_again(monkeypatch):
    saved, _asked = _served(monkeypatch, registered=["sessions"])
    with pytest.raises(ApiError) as refused:
        await discovery_schema.define_source_table(MagicMock(), "cache", SESSIONS)
    assert refused.value.code == "discovery.defined_table_registered"
    saved.assert_not_awaited()


async def test_saving_a_mapping_keeps_everything_else_of_the_source_as_stored(monkeypatch):
    from provisa.api import source_commands
    from provisa.api.admin.schema_mutation import Mutation

    row = defaultdict(
        lambda: None,
        id="cache",
        type="redis",
        host="broker",
        port=6379,
        password_ref="${env:CACHE_PW}",
        mapping={"db": 2},
        cache_ttl=300,
    )
    update = AsyncMock(return_value=SimpleNamespace(success=True, message="", code=None, params={}))
    monkeypatch.setattr(Mutation, "update_source", update)
    info = SimpleNamespace(context={})
    await source_commands.save_mapping(info, row, {"db": 2, "tables": [{"name": "sessions"}]})
    asked, saved = update.await_args.args
    assert asked is info
    assert json.loads(saved.mapping_json) == {"db": 2, "tables": [{"name": "sessions"}]}
    assert (saved.id, saved.host, saved.port) == ("cache", "broker", 6379)
    assert (saved.password, saved.cache_ttl) == ("${env:CACHE_PW}", 300)
