# Copyright (c) 2026 Kenneth Stott
# Canary: 2e7a9b14-6d3f-4c81-a5e0-8f12c4b97d36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Redis source as a built-in code source (REQ-2489): its tables (declared, and recorded from the
key prefixes it is registered from), each read compiled into a plan in Redis's own query form, its
password held as a declared secret, and its code written only on an engine with no native Redis
connector of its own."""

# Requirements: REQ-2489, REQ-2486, REQ-2234

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.redis import code_source as rc

pytestmark = pytest.mark.unit

DECLARED = {
    "name": "status",
    "key_pattern": "st:*",
    "key_column": "id",
    "value_type": "string",
}


def _context(**given) -> dict:
    return {"filters": [], "order_by": [], "limit": None, "columns": ["key", "name"], **given}


def _config(mapping: dict) -> dict:
    return rc.configuration(rc.Server("redis.example", 6379, None), mapping)


AGENTS = {rc.SERVED_TABLES: {"agent": [["key", "varchar"], ["name", "varchar"]]}}


def test_tables_are_the_declared_and_the_recorded():
    tables = rc.tables_of({"tables": [DECLARED], **AGENTS})
    assert sorted(tables) == ["agent", "status"]
    assert tables["status"]["columns"] == [
        {"name": "id", "field": None, "decoding": "text"},
        {"name": "value", "field": None, "decoding": "text"},
    ]
    assert tables["agent"]["key_pattern"] == "agent:*"
    assert [c["name"] for c in tables["agent"]["columns"]] == ["key", "name"]


def test_a_registered_prefix_table_is_recorded_once():
    registered = [
        {
            "table_name": "agent",
            "columns": [
                {"column_name": "key", "data_type": "varchar", "native_filter_type": None},
                {"column_name": "team", "data_type": "varchar", "native_filter_type": None},
            ],
        },
        {"table_name": "status", "columns": []},  # declared: served from its declaration
    ]
    mapping = {"tables": [DECLARED], **AGENTS}
    wanted = rc.served_tables(mapping, registered)
    assert wanted == {"agent": [["key", "varchar"], ["name", "varchar"], ["team", "varchar"]]}
    assert rc.served_tables({**mapping, rc.SERVED_TABLES: wanted}, registered) is None


def test_an_odd_prefix_and_field_are_served():
    config = _config({rc.SERVED_TABLES: {"user-sessions": [["key", "varchar"], ["a b", "text"]]}})
    manifest = rc.RedisCode(config).manifest()
    assert manifest.export("user-sessions") is not None


def test_a_column_of_no_redis_type_refuses_its_tables_read_by_name():
    config = _config(
        {
            rc.SERVED_TABLES: {
                "agent": [["key", "varchar"], ["photo", "blob"]],
                "other": [["key", "varchar"], ["n", "varchar"]],
            }
        }
    )
    assert rc.RedisCode(config).manifest().export("agent") is not None
    with pytest.raises(rc.ReadRefused, match="'photo' of type 'blob'"):
        rc.compiled_read(config, "agent", _context(columns=["key"]))
    assert rc.compiled_read(config, "other", _context(columns=["key"]))["match"] == "other:*"


def test_a_json_column_and_one_declaring_no_type_are_read_as_text():
    config = _config(
        {
            "tables": [
                {
                    "name": "doc",
                    "key_pattern": "doc:*",
                    "key_column": "id",
                    "value_type": "hash",
                    "columns": [{"name": "body", "data_type": "json"}, {"name": "title"}],
                }
            ]
        }
    )
    columns = {c["name"]: c["decoding"] for c in config["tables"]["doc"]["columns"]}
    assert columns == {"id": "text", "body": "json", "title": "text"}


def test_a_source_with_no_tables_yet_has_code():
    config = _config({})
    assert config["tables"] == {}
    assert rc.RedisCode(config).manifest().exports == ()


def test_a_declared_hash_table_declaring_no_columns_serves_its_registered_ones():
    mapping = {
        "tables": [{"name": "agent", "key_pattern": "ag:*", "key_column": "k"}],
    }
    registered = [
        {
            "table_name": "agent",
            "columns": [
                {"column_name": "k", "data_type": "varchar"},
                {"column_name": "name", "data_type": "varchar"},
            ],
        }
    ]
    recorded = rc.served_tables(mapping, registered)
    assert recorded == {"agent": [["k", "varchar"], ["name", "varchar"]]}
    config = _config({**mapping, rc.SERVED_TABLES: recorded})
    table = config["tables"]["agent"]
    assert table["key_pattern"] == "ag:*"
    assert [c["name"] for c in table["columns"]] == ["k", "name"]


def test_an_equality_on_the_key_names_the_keys():
    plan = rc.compiled_read(
        _config(AGENTS),
        "agent",
        _context(
            filters=[
                {"column": "key", "op": "in", "value": ["agent:2", "agent:1", "agent:2"]},
                {"column": "key", "op": "eq", "value": "agent:2"},
            ],
            limit=5,
        ),
    )
    assert plan["keys"] == ["agent:2"]
    assert plan["columns"] == ["name"]
    assert plan["limit"] == 5


def test_a_like_on_the_key_narrows_the_match():
    plan = rc.compiled_read(
        _config(AGENTS),
        "agent",
        _context(filters=[{"column": "key", "op": "like", "value": "agent:1%"}]),
    )
    assert plan["keys"] is None
    assert plan["match"] == "agent:1*"
    assert plan["where"] == [
        {"column": "key", "op": "like", "decoding": "text", "values": ["agent:1%"]}
    ]


def test_a_like_wider_than_the_tables_pattern_keeps_the_pattern():
    plan = rc.compiled_read(
        _config(AGENTS),
        "agent",
        _context(filters=[{"column": "key", "op": "like", "value": "%:1"}]),
    )
    assert plan["match"] == "agent:*"
    assert plan["where"][0]["values"] == ["%:1"]


def test_a_like_is_globbed_with_redis_specials_escaped():
    assert rc.like_glob("a*b_c%") == "a\\*b*c*"
    assert rc.like_glob("50\\%[x]?") == "50%\\[x\\]\\?"


def test_a_filter_redis_has_no_form_for_keeps_no_limit():
    plan = rc.compiled_read(
        _config(AGENTS),
        "agent",
        _context(filters=[{"column": "name", "op": "gt", "value": "B"}], limit=3),
    )
    assert plan["where"] == []
    assert plan["limit"] is None
    assert plan["match"] == "agent:*"


def test_an_order_keeps_no_limit():
    plan = rc.compiled_read(
        _config(AGENTS),
        "agent",
        _context(order_by=[{"column": "name", "descending": False, "nulls_first": False}], limit=3),
    )
    assert plan["limit"] is None


def test_a_typed_columns_filter_is_left_to_the_engine():
    config = _config({rc.SERVED_TABLES: {"t": [["key", "varchar"], ["n", "integer"]]}})
    plan = rc.compiled_read(
        config,
        "t",
        _context(columns=["n"], filters=[{"column": "n", "op": "eq", "value": "5"}], limit=1),
    )
    assert plan["where"] == []
    assert plan["limit"] is None


def test_a_typed_columns_comparison_is_applied_by_the_worker():
    config = _config(
        {
            rc.SERVED_TABLES: {
                "t": [["key", "varchar"], ["n", "integer"], ["on", "boolean"], ["d", "date"]]
            }
        }
    )
    plan = rc.compiled_read(
        config,
        "t",
        _context(
            columns=["n"],
            filters=[
                {"column": "n", "op": "gte", "value": 5},
                {"column": "on", "op": "eq", "value": True},
                {"column": "d", "op": "lt", "value": {"$day": "1970-01-11"}},
            ],
            limit=2,
        ),
    )
    assert plan["where"] == [
        {"column": "n", "op": "gte", "decoding": "integer", "values": [5]},
        {"column": "on", "op": "eq", "decoding": "boolean", "values": [True]},
        {"column": "d", "op": "lt", "decoding": "date", "values": [10]},
    ]
    assert plan["limit"] == 2


def test_a_range_over_text_is_left_to_the_engine():
    plan = rc.compiled_read(
        _config(AGENTS),
        "agent",
        _context(filters=[{"column": "name", "op": "lt", "value": "M"}], limit=1),
    )
    assert plan["where"] == []
    assert plan["limit"] is None


def test_a_zset_table_is_refused_at_its_read():
    config = _config(
        {
            "tables": [
                {
                    "name": "z",
                    "key_pattern": "z:*",
                    "key_column": "k",
                    "value_type": "zset",
                    "columns": [{"name": "m", "data_type": "VARCHAR"}],
                }
            ]
        }
    )
    with pytest.raises(rc.ReadRefused, match="zset"):
        rc.compiled_read(config, "z", _context(columns=["k"]))


def test_the_password_is_held_as_its_declared_secret(tmp_path):
    found = rc.Server("redis.example", 6379, "${secret:redis}")
    assert rc.declared_secrets(found) == {"credential": "${secret:redis}"}
    rc.write_code(tmp_path, rc.configuration(found, AGENTS))
    assert rc.load_config(tmp_path)["password"] == {"$secret": "credential"}
    assert rc.RedisCode.load(tmp_path).operations()["password"] == {"$secret": "credential"}


def test_a_literal_password_is_refused():
    with pytest.raises(BundleRefused, match="reference"):
        rc.declared_secrets(rc.Server("redis.example", 6379, "plain"))


def test_a_source_naming_no_host_or_port_reaches_the_ones_its_reader_does():
    assert rc.server(None, None, None) == rc.Server("localhost", 6379, None)
    assert rc.server("redis.example", 6380, "").password is None


def test_the_served_tables_record_is_written_by_the_build_not_a_person():
    from provisa.codesource.languages import BUILTIN_RECORDED

    assert rc.SERVED_TABLES in BUILTIN_RECORDED


@pytest.mark.parametrize(
    ("build", "written"),
    [("build_trino_engine", False), ("build_duckdb_engine", True), ("build_pg_engine", True)],
)
def test_the_code_is_written_only_where_no_native_connector_reads_redis(build, written):
    from provisa.codesource.attach import reads_natively
    from provisa.federation import engine as engine_module

    state = SimpleNamespace(
        federation_engine=SimpleNamespace(engine=getattr(engine_module, build)())
    )
    assert reads_natively(state, "redis") is not written
    assert reads_natively(state, "openapi") is False  # a land reach is no native connector


def _source(source_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{source_type}-src",
        type=SimpleNamespace(value=source_type),
        federation_hints={},
        mapping={"code": {"kind": "builtin"}},
    )


def test_trino_keeps_its_redis_connector():
    from provisa.federation import engine as engine_module
    from provisa.federation import trino_connectors

    engine = engine_module.build_trino_engine()
    assert "redis" not in engine.code_host_types
    chosen = engine.connector_for_source(_source("redis"))
    assert isinstance(chosen, trino_connectors.TrinoRedisConnector)


@pytest.mark.parametrize("build", ["build_duckdb_engine", "build_pg_engine"])
def test_redis_is_attached_through_the_code_host_where_no_native_connector_is(build):
    from provisa.federation import engine as engine_module
    from provisa.federation.codehost_connectors import CodeHost

    engine = getattr(engine_module, build)()
    assert "redis" in engine.code_host_types
    assert isinstance(engine.connector_for_source(_source("redis")), CodeHost)


def test_a_save_on_an_engine_reading_redis_natively_writes_no_code(monkeypatch):
    """On Trino a Redis source is saved as it is: nothing is written, and Redis is not reached
    (its host here resolves nowhere)."""
    import asyncio

    from provisa.api.admin._code_source_registration import record_code
    from provisa.codesource import attach, builtin

    monkeypatch.setattr(attach, "reads_natively", lambda state, source_type: True)
    mapping: dict = {}
    reached = builtin.Reached("redis", 6379, "", "", "plain-password")
    assert (
        asyncio.run(record_code("r", "redis", mapping, None, base_url=None, reached=reached))
        is None
    )
    assert mapping == {}


def test_the_tables_a_config_registers_are_served_from_the_apply():
    from provisa.core.config_loader import _record_config_tables

    table = SimpleNamespace(
        source_id="r",
        table_name="regions",
        columns=[
            SimpleNamespace(name="key", data_type="varchar", native_filter_type=None),
            SimpleNamespace(name="label", data_type="varchar", native_filter_type=None),
            SimpleNamespace(name="later", data_type=None, native_filter_type=None),
        ],
    )
    other = SimpleNamespace(source_id="pg", table_name="orders", columns=[])
    mapping: dict = {}
    _record_config_tables(SimpleNamespace(tables=[table, other]), "r", mapping)
    assert mapping == {rc.SERVED_TABLES: {"regions": [["key", "varchar"], ["label", "varchar"]]}}


def test_a_column_registered_again_with_another_type_is_served_as_that_type():
    def registered(data_type: str) -> list[dict]:
        return [
            {
                "table_name": "agent",
                "columns": [
                    {"column_name": "key", "data_type": "varchar"},
                    {"column_name": "name", "data_type": data_type},
                ],
            }
        ]

    retyped = rc.served_tables(AGENTS, registered("integer"))
    assert retyped == {"agent": [["key", "varchar"], ["name", "integer"]]}
    assert rc.served_tables(AGENTS, registered("VARCHAR")) is None  # read alike: kept


@pytest.mark.parametrize(
    ("data_type", "read"),
    [
        ("character varying(20)", "text"),
        ("uuid", "text"),
        ("int8", "integer"),
        ("double precision", "double"),
        ("numeric(10,2)", "decimal"),
        ("bool", "boolean"),
        ("date", "date"),
        ("timestamp with time zone", "timestamp"),
        ("jsonb", "json"),
        ("interval", None),
        ("bytea", None),
    ],
)
def test_each_ir_type_is_read_as_its_decoding(data_type, read):
    assert rc.decoding(data_type) == read
