# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0b7c52-6e1d-4a9b-8c47-d2a95e60b1f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table a person defines on a Redis, Elasticsearch or Prometheus source (REQ-2234).

Register tables lists what the source's server names: a key prefix, an index, a metric. A table
read another way (keys of a pattern, the indices of a pattern, a metric over its own range) is an
entry of the source's mapping (``mapping.tables``, REQ-251), which the source's reader and the
column introspection read the table by. It is written here, before the table is registered.
"""

# Requirements: REQ-250, REQ-251, REQ-2234

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from provisa.api.errors import ApiError
from provisa.prometheus.fetch import range_seconds
from provisa.redis.source import ValueType, required_key_pattern

DEFINABLE_TYPES = frozenset({"redis", "elasticsearch", "prometheus"})


class DefinedColumn(BaseModel):
    name: str
    data_type: str
    # Where the value is read from: a Redis hash field, an Elasticsearch dot-path. None: the name.
    path: str | None = None


class DefinedTable(BaseModel):
    """The table as Register tables sends it; each type takes its own fields."""

    name: str
    columns: list[DefinedColumn] = []
    key_pattern: str | None = None
    key_column: str | None = None
    value_type: Literal["hash", "string", "zset", "list"] = "hash"
    index: str | None = None
    metric: str | None = None
    value_column: str | None = None
    default_range: str | None = None


def _given(value: str | None, field: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ApiError(
            400, "discovery.defined_table_field_required", f"A {field} is required.", field=field
        )
    return text


def _redis_entry(table: DefinedTable, name: str, *, live: bool) -> dict:
    pattern = _given(table.key_pattern, "key_pattern")
    value_type = table.value_type
    if live and pattern != required_key_pattern(name):
        raise ApiError(
            400,
            "discovery.defined_table_key_pattern_unreadable",
            f"This engine reads Redis table {name!r} from the keys {required_key_pattern(name)!r} "
            f"only, not {pattern!r}. Name the table after its key prefix.",
            table=name,
            expected=required_key_pattern(name),
            pattern=pattern,
        )
    if not live and value_type not in (ValueType.HASH, ValueType.STRING):
        raise ApiError(
            400,
            "discovery.defined_table_value_type_unreadable",
            f"Redis values of type {value_type!r} cannot be read on this engine: hash and string "
            "can.",
            value_type=value_type,
        )
    return {
        "name": name,
        "key_pattern": pattern,
        "key_column": _given(table.key_column, "key_column"),
        "value_type": value_type,
        "columns": [
            {"name": c.name, "data_type": c.data_type, "field": c.path or c.name}
            for c in table.columns
        ],
    }


def _elasticsearch_entry(table: DefinedTable, name: str) -> dict:
    return {
        "name": name,
        "index": _given(table.index, "index"),
        "columns": [
            {"name": c.name, "data_type": c.data_type, "path": c.path or c.name}
            for c in table.columns
        ],
    }


def _prometheus_entry(table: DefinedTable, name: str) -> dict:
    spec = _given(table.default_range, "default_range")
    try:
        range_seconds(spec)
    except ValueError as refused:
        raise ApiError(
            400,
            "discovery.defined_table_range_invalid",
            str(refused),
            range=spec,
        ) from None
    value_column = _given(table.value_column, "value_column")
    return {
        "name": name,
        "metric": _given(table.metric, "metric"),
        "value_column": value_column,
        "default_range": spec,
        "labels_as_columns": [
            c.name for c in table.columns if c.name not in ("timestamp", value_column)
        ],
    }


def mapping_entry(source_type: str, table: DefinedTable, *, live: bool) -> dict:
    """``table`` as the ``mapping.tables`` entry its source's reader takes. ``live``: the bound
    engine reads the type through its own connector, which knows no such entry but a Redis one
    named after its key prefix."""
    if source_type not in DEFINABLE_TYPES:
        raise ApiError(
            400,
            "discovery.schema_discovery_unsupported",
            f"A table of a {source_type!r} source is not defined by a mapping.",
            source_type=source_type,
        )
    name = _given(table.name, "name")
    if source_type == "redis":
        return _redis_entry(table, name, live=live)
    if live:
        raise ApiError(
            400,
            "discovery.defined_table_engine_reads_live",
            f"This engine reads {source_type!r} through its own connector, which has no defined "
            "tables. Pick the table from the list.",
            source_type=source_type,
        )
    if source_type == "elasticsearch":
        return _elasticsearch_entry(table, name)
    return _prometheus_entry(table, name)


def with_entry(mapping: dict, entry: dict) -> dict:
    """``mapping`` declaring ``entry``, in place of one of its name."""
    others = [t for t in mapping.get("tables", []) if t.get("name") != entry["name"]]
    return {**mapping, "tables": [*others, entry]}


def refuse_registered(name: str, registered: set[str]) -> None:
    """A registered table keeps the definition it is read by."""
    if name in registered:
        raise ApiError(
            409,
            "discovery.defined_table_registered",
            f"Table {name!r} of this source is already registered.",
            table=name,
        )
