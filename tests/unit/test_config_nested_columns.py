# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e7c15-8d2a-4f60-a1c4-5e7f0d9b2a86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1965: a configuration's natively nested column is settled as admin registration settles
one. Declared with its native type (``bigint[]``), it registers as json with its hidden
attributes; carrying a native type and registered as another type than json, it is refused with
registration's own named error (``schema.column_natively_nested``)."""

# Requirements: REQ-1965, REQ-1426

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from provisa.core import config_loader
from provisa.core.models import Column, Source, Table
from provisa.core.nested_columns import NativelyNestedRefused, settle_declared_columns

_BENCH = Path(__file__).resolve().parents[2] / "demo" / "named" / "perf" / "bench"


def _hidden(column: Column) -> tuple:
    return (
        column.data_type,
        column.array_depth,
        column.element_type,
        column.native_type,
        column.native_platform,
    )


def test_a_column_declared_as_a_native_array_registers_as_json_with_its_attributes():
    column = Column(name="ids", data_type="bigint[]", visible_to=[])

    settle_declared_columns([column], "postgresql")

    assert _hidden(column) == ("json", 1, "bigint", "bigint[]", "postgresql")


def test_an_engine_spelling_of_an_array_is_settled_by_the_same_decision():
    column = Column(name="tags", data_type="array(varchar)", visible_to=[])

    settle_declared_columns([column], "trino")

    assert _hidden(column) == ("json", 1, "text", "array(varchar)", "trino")


def test_a_struct_registers_as_plain_json_with_its_native_type():
    column = Column(name="pt", data_type="row(x integer, y integer)", visible_to=[])

    settle_declared_columns([column], "trino")

    assert _hidden(column) == ("json", 0, None, "row(x integer, y integer)", "trino")


def test_a_derived_views_array_column_has_no_platform_to_cast_into():
    column = Column(name="ids", data_type="integer[]", visible_to=[])

    settle_declared_columns([column], None)

    assert _hidden(column) == ("json", 1, "integer", "integer[]", None)


@pytest.mark.parametrize(
    "data_type", ["bigint", "varchar(64)", "numeric(10,2)", "timestamp with time zone", "json"]
)
def test_a_column_that_is_not_natively_nested_is_left_as_declared(data_type):
    column = Column(name="c", data_type=data_type, visible_to=[])

    settle_declared_columns([column], "postgresql")

    assert _hidden(column) == (data_type, 0, None, None, None)


def test_a_stored_models_nested_column_keeps_its_recorded_attributes():
    column = Column(
        name="tags",
        data_type="json",
        visible_to=[],
        array_depth=1,
        element_type="text",
        native_type="text[]",
        native_platform="postgresql",
    )

    settle_declared_columns([column], "postgresql")

    assert _hidden(column) == ("json", 1, "text", "text[]", "postgresql")


def test_a_nested_column_registered_as_another_type_is_refused_by_name():
    column = Column(
        name="tags",
        data_type="text",
        visible_to=[],
        native_type="text[]",
        native_platform="postgresql",
    )

    with pytest.raises(NativelyNestedRefused) as refused:
        settle_declared_columns([column], "postgresql")

    assert refused.value.code == "schema.column_natively_nested"
    assert refused.value.params == {"column": "tags", "native_type": "text[]", "type": "text"}


def test_a_character_columns_native_type_is_no_nested_one():
    column = Column(
        name="code",
        data_type="text",
        visible_to=[],
        native_type="varchar(10)",
        native_platform="postgresql",
    )

    settle_declared_columns([column], "postgresql")

    assert _hidden(column) == ("text", 0, None, "varchar(10)", "postgresql")


def test_a_parameter_and_an_embedding_stay_the_arrays_they_are():
    parameter = Column(
        name="_nf_query",
        data_type="array(double)",
        visible_to=[],
        native_filter_type="query_arg",
        native_filter_required=True,
    )
    embedding = Column(
        name="vec",
        data_type="array(float)",
        visible_to=[],
        embedding=True,
        embedding_model="m",
    )

    settle_declared_columns([parameter, embedding], "postgresql")

    assert _hidden(parameter) == ("array(double)", 0, None, None, None)
    assert _hidden(embedding) == ("array(float)", 0, None, None, None)


def _table(*columns: Column, source_id: str = "pg") -> Table:
    return Table(
        source_id=source_id,
        domain_id="d",
        schema="public",
        table="t",
        columns=list(columns),
    )


@pytest.fixture
def stored(monkeypatch) -> list[Table]:
    """The tables the repository is asked to store."""
    upserted: list[Table] = []

    async def _upsert(_conn, table, **_kw):
        upserted.append(table)
        return 1

    monkeypatch.setattr(config_loader.table_repo, "upsert", _upsert)
    return upserted


async def test_the_config_loader_stores_a_declared_array_typed(stored):
    src = Source(id="pg", type="postgresql", host="h", port=5432, database="db", username="u")
    tbl = _table(Column(name="ids", data_type="bigint[]", visible_to=[]))

    await config_loader._upsert_single_table(object(), None, tbl, src, {}, frozenset())

    assert [_hidden(c) for c in stored[0].columns] == [
        ("json", 1, "bigint", "bigint[]", "postgresql")
    ]


async def test_a_table_of_a_source_held_only_in_the_control_plane_takes_its_kind(
    stored, monkeypatch
):
    async def _get(_conn, source_id):
        return {"id": source_id, "type": "duckdb"}

    monkeypatch.setattr(config_loader.source_repo, "get", _get)
    tbl = _table(Column(name="ids", data_type="integer[]", visible_to=[]))

    await config_loader._upsert_single_table(object(), None, tbl, None, {}, frozenset())

    assert _hidden(stored[0].columns[0]) == ("json", 1, "integer", "integer[]", "duckdb")


async def test_the_config_loader_refuses_a_nested_column_registered_as_another_type(stored):
    src = Source(id="pg", type="postgresql", host="h", port=5432, database="db", username="u")
    tbl = _table(
        Column(name="tags", data_type="text", visible_to=[], native_type="text[]"),
    )

    with pytest.raises(NativelyNestedRefused):
        await config_loader._upsert_single_table(object(), None, tbl, src, {}, frozenset())

    assert stored == []


def test_the_bench_config_serves_its_arrays_typed():
    sys.path.insert(0, str(_BENCH))
    import competitor_check as cc
    import pg_types as pt
    import types_check as tc

    config = tc.provisa_config(yaml.safe_load((cc.PERF / "config.yaml").read_text()))
    arrays = next(t for t in config["tables"] if t["table"] == "ty_array_each")
    columns = [Column(**c) for c in arrays["columns"]]

    settle_declared_columns(columns, "postgresql")

    by_name = {c.name: c for c in columns}
    for declared in pt.family("ty_array_each").columns:
        column = by_name[declared.name]
        assert (column.data_type, column.native_type) == ("json", declared.ddl), declared.name
    assert _hidden(by_name["a_int8"]) == ("json", 1, "bigint", "bigint[]", "postgresql")
    assert _hidden(by_name["a_text"]) == ("json", 1, "text", "text[]", "postgresql")
    assert _hidden(by_name["a_numeric_20_5"]) == (
        "json",
        1,
        "numeric(20,5)",
        "numeric(20,5)[]",
        "postgresql",
    )
