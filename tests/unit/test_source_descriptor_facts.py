# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2251: the reach, driver, adapter, loader, landing, write and configuration facts each
descriptor declares equal the hand-kept sets they stand for."""

from __future__ import annotations

from provisa.core import config_loader as cl
from provisa.core import source_registry as sr
from provisa.core import source_type_descriptor as std
from provisa.events import source_loader as sl
from provisa.executor import writable as wr
from provisa.executor.drivers import registry as dr
from provisa.federation import strategy as fs
from provisa.source_adapters import registry as ar


def _resolved(spec: str):
    return std.resolve(spec)


class TestReach:
    def test_drivers(self):
        assert set(std.declared("driver")) == set(dr._DRIVER_FACTORIES)

    def test_each_driver_is_the_one_its_factory_builds(self):
        def build(make):
            try:
                driver = make()
            except ImportError as exc:
                return ("ImportError", str(exc))
            return (type(driver), sorted(vars(driver).items(), key=lambda kv: kv[0]).__repr__())

        for t, factory in dr._DRIVER_FACTORIES.items():
            spec = std.declared("driver")[t]
            made = build(lambda: _resolved(spec)())
            assert made[0] == build(factory)[0], t

    def test_sqlalchemy_drivers(self):
        assert dict(std.declared("sqlalchemy_driver")) == dr._SQLALCHEMY_FALLBACK

    def test_direct_sampling(self):
        assert std.types_with("direct_block_sample") == dr._DIRECT_BLOCK_SAMPLE
        assert std.types_with("direct_key_range") == dr._DIRECT_KEY_RANGE

    def test_adapters(self):
        assert dict(std.declared("adapter")) == ar._ADAPTER_MAP

    def test_adapter_fetch(self):
        assert std.types_with("adapter_fetch") == sl._ADAPTER_FETCH_ONLY


class TestLanding:
    def test_materialize_only(self):
        assert std.types_with("materialize_only") == fs._MATERIALIZE_ONLY

    def test_pgwire_replica(self):
        assert std.types_with("pgwire_replica") == fs._CONNECTOR_PGWIRE_REPLICA

    def test_path_columns(self):
        assert dict(std.declared("path_columns")) == sr.PATH_COLUMNS

    def test_row_fetch_by_keys(self):
        assert dict(std.declared("row_fetch_by_keys")) == sr.ROW_FETCH_BY_KEYS
        assert std.types_with("row_fetch_by_keys_per_table") == sr.ROW_FETCH_BY_KEYS_PER_TABLE
        assert dict(std.declared("row_materialize_refused")) == sr._ROW_MATERIALIZE_REFUSED


class TestWrite:
    def test_write_facts(self):
        assert std.types_with("pgwire_server_written") == wr.PGWIRE_SERVER_WRITTEN
        assert std.types_with("pgwire_server_returns_rows") == wr.PGWIRE_SERVER_RETURNS_ROWS
        assert std.types_with("api_written") == wr.API_WRITTEN
        assert std.types_with("write_returns_no_rows") == wr._TYPE_RETURNS_NO_ROWS
        assert std.types_with("runs_with_write") == wr._TYPE_RUNS_WITH_WRITE
        assert dict(std.declared("write_refused_forms")) == wr._TYPE_REFUSED_FORMS


class TestConfiguration:
    def test_query_template_required(self):
        assert std.types_with("query_template_required") == cl._QUERY_API_TYPES

    def test_takes_arguments(self):
        assert std.types_with("takes_arguments") == cl._ARGUMENT_SOURCE_TYPES

    def test_live_strategies(self):
        declared = {n: set(s) for n, s in std.declared("live_strategies").items() if s != {"poll"}}
        assert declared == cl._STRATEGIES_BY_SOURCE_TYPE

    def test_cdc_sets(self):
        strategies = std.declared("live_strategies")
        debezium = {n for n, s in strategies.items() if "debezium" in s}
        assert debezium == cl._CDC_BLOCK_ALLOWED_SOURCE_TYPES
        assert {n for n in debezium if "native" not in strategies[n]} == (
            cl._CDC_DEBEZIUM_SOURCE_TYPES
        )
