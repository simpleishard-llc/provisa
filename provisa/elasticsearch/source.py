# Copyright (c) 2026 Kenneth Stott
# Canary: e5f6a7b8-c9d0-1234-5678-901234ef0123
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Elasticsearch source mapping — index discovery + nested flattening (REQ-250).

Generates the engine Elasticsearch connector catalog properties. Supports
schema inference from ES index mappings with nested field flattening.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# Requirements: REQ-017, REQ-250, REQ-251, REQ-252

# Complete Elasticsearch field data type → IR type map (ES 8.x/9.x). Kept exhaustive
# so a real index mapping never hits the unmapped-type guard; only a genuinely novel
# (future/invalid) type string raises. Source: Elasticsearch "Field data types" ref.
ES_TYPE_TO_IR = {
    # Numeric
    "long": "BIGINT",
    "integer": "INTEGER",
    "short": "SMALLINT",
    "byte": "smallint",  # postgres-dialect IR (no TINYINT)
    "unsigned_long": "BIGINT",
    "double": "DOUBLE",
    "float": "REAL",
    "half_float": "REAL",
    "scaled_float": "DOUBLE",
    # Boolean
    "boolean": "BOOLEAN",
    # Date/time: an Elasticsearch date is an instant, held in UTC (REQ-2050).
    "date": "timestamptz",
    "date_nanos": "timestamptz",
    # Binary / hash
    "binary": "bytea",
    "murmur3": "VARCHAR",
    # Keyword & text family (all string-shaped)
    "keyword": "VARCHAR",
    "constant_keyword": "VARCHAR",
    "wildcard": "VARCHAR",
    "text": "VARCHAR",
    "match_only_text": "VARCHAR",
    "pattern_text": "VARCHAR",
    "annotated_text": "VARCHAR",
    "completion": "VARCHAR",
    "search_as_you_type": "VARCHAR",
    "semantic_text": "VARCHAR",
    "token_count": "INTEGER",
    # Identifiers / misc scalars
    "ip": "inet",  # REQ-2171
    "version": "VARCHAR",
    # Objects / relational (rendered as JSON text)
    "object": "VARCHAR",
    "nested": "VARCHAR",
    "flattened": "VARCHAR",
    "join": "VARCHAR",
    "passthrough": "VARCHAR",
    "alias": "VARCHAR",
    # Range types: PostgreSQL's (REQ-2171). An ip_range has no PostgreSQL range type.
    "integer_range": "int4range",
    "long_range": "int8range",
    "float_range": "numrange",
    "double_range": "numrange",
    "date_range": "tstzrange",  # an Elasticsearch date is an instant
    "ip_range": "VARCHAR",
    # Spatial (REQ-2171): geo_* are geodetic, PostGIS geography; point and shape are cartesian,
    # PostGIS geometry.
    "geo_point": "geography",
    "geo_shape": "geography",
    "point": "geometry",
    "shape": "geometry",
    # Vector / ranking
    "dense_vector": "VARCHAR",
    "sparse_vector": "VARCHAR",
    "rank_feature": "REAL",
    "rank_features": "VARCHAR",
    # Aggregate / sketch
    "aggregate_metric_double": "VARCHAR",
    "histogram": "VARCHAR",
    "exponential_histogram": "VARCHAR",
    "tdigest": "VARCHAR",
    # Query
    "percolator": "VARCHAR",
}


@dataclass
class ESColumn:  # REQ-251
    """Column definition with optional nested path mapping."""

    name: str
    data_type: str  # the engine type
    path: str | None = None  # ES field path (e.g., "request.method")


@dataclass
class ESTableConfig:  # REQ-251
    """Table mapped from an Elasticsearch index or index pattern."""

    name: str
    index: str  # Index name or pattern (e.g., "nginx-access-*")
    discover: bool = False
    columns: list[ESColumn] = field(default_factory=list)


@dataclass
class ESSourceConfig:  # REQ-250, REQ-251
    """Elasticsearch source connection + table mappings."""

    id: str
    host: str = "localhost"
    port: int = 9200
    tls: bool = False
    auth_user: str | None = None
    auth_password: str | None = None
    tables: list[ESTableConfig] = field(default_factory=list)


def generate_catalog_properties(config: ESSourceConfig) -> dict[str, str]:  # REQ-250
    """Generate the engine Elasticsearch connector catalog properties."""
    props = {
        "connector.name": "elasticsearch",
        "elasticsearch.host": config.host,
        "elasticsearch.port": str(config.port),
        "elasticsearch.default-schema-name": "default",
    }
    if config.tls:
        props["elasticsearch.tls.enabled"] = "true"
    if config.auth_user:
        props["elasticsearch.auth.user"] = config.auth_user
    if config.auth_password:
        props["elasticsearch.auth.password"] = config.auth_password
    return props


def generate_table_definitions(config: ESSourceConfig) -> list[dict]:  # REQ-250, REQ-251
    """Generate table definition entries for each configured index."""
    definitions = []
    for table in config.tables:
        entry = {
            "tableName": table.name,
            "index": table.index,
            "discover": table.discover,
            "columns": [],
        }
        for col in table.columns:
            col_def = {
                "name": col.name,
                "type": col.data_type,
                "sourcePath": col.path or col.name,
            }
            entry["columns"].append(col_def)
        definitions.append(entry)
    return definitions


def discover_schema(index_mapping: dict) -> list[dict]:  # REQ-252
    """Infer columns from an Elasticsearch index mapping.

    Args:
        index_mapping: The ``mappings.properties`` dict from an ES
            GET /<index>/_mapping response.

    Returns:
        List of column definition dicts with flattened nested paths.
    """
    columns: list[dict] = []
    _flatten_mapping(index_mapping, "", columns)
    return columns


def _merged_properties(into: dict, more: dict, prefix: str = "") -> dict:
    """The fields of two indices of one pattern together. A field the two type differently has no
    one column type, and is refused by name."""
    merged = dict(into)
    for name, field_def in more.items():
        held = merged.get(name)
        if held is None:
            merged[name] = field_def
            continue
        path = f"{prefix}{name}"
        if "properties" in held and "properties" in field_def:
            nested = _merged_properties(held["properties"], field_def["properties"], f"{path}.")
            merged[name] = {**held, "properties": nested}
        elif "properties" in held or "properties" in field_def:
            raise ValueError(f"field {path!r} is an object in one index and a value in another")
        elif ES_TYPE_TO_IR.get(held.get("type"), "text") != ES_TYPE_TO_IR.get(
            field_def.get("type"), "text"
        ):
            raise ValueError(
                f"field {path!r} is {held.get('type')!r} in one index and "
                f"{field_def.get('type')!r} in another"
            )
    return merged


def extract_mapping_properties(mapping_response: dict, index: str) -> dict:  # REQ-252
    """Extract ``mappings.properties`` from a GET /<index>/_mapping response (REQ-252).

    ES returns ``{<index>: {"mappings": {"properties": {...}}}}``, keyed by each concrete index an
    alias or a pattern (``logs-*``) covers: the fields of all of them are the table's (REQ-2234).
    """
    entry = mapping_response.get(index)
    entries = [entry] if entry is not None else list(mapping_response.values())
    if not any(entries):
        raise ValueError(f"no mapping returned for Elasticsearch index {index!r}")
    found = [(e.get("mappings") or {}).get("properties") for e in entries]
    # An index of the pattern with no document yet has no fields to add.
    typed = [properties for properties in found if properties is not None]
    if not typed:
        raise ValueError(f"Elasticsearch index {index!r} has no mappings.properties")
    merged = typed[0]
    for properties in typed[1:]:
        merged = _merged_properties(merged, properties)
    return merged


def fetch_index_mapping(host: str, port: int, index: str, use_ssl: bool = False) -> dict:  # REQ-252
    """Fetch the live ``mappings.properties`` for an index via GET /<index>/_mapping (REQ-252).

    Raises on any transport/HTTP error — discovery must not silently produce empty columns.
    """
    import httpx

    from provisa.security import sandbox_egress

    scheme = "https" if use_ssl else "http"
    url = f"{scheme}://{host}:{port}/{index}/_mapping"
    # REQ-2006: a held org's source is checked at each connection, each request.
    with httpx.Client(timeout=10.0, event_hooks=sandbox_egress.http_sync_event_hooks()) as client:
        resp = client.get(url)
    resp.raise_for_status()
    return extract_mapping_properties(resp.json(), index)


def _flatten_mapping(properties: dict, prefix: str, columns: list[dict]) -> None:
    """Recursively flatten nested ES mapping properties."""
    for field_name, field_def in sorted(properties.items()):
        full_path = f"{prefix}{field_name}" if not prefix else f"{prefix}{field_name}"

        # Nested objects have their own 'properties'
        nested_props = field_def.get("properties")
        if nested_props:
            _flatten_mapping(nested_props, f"{full_path}.", columns)
            continue

        if "type" not in field_def:
            raise ValueError(f"ES field {full_path!r} has neither 'type' nor 'properties'")
        es_type = field_def["type"]
        # REQ-2171: a field type naming none of the IR's is text, in the source's text form.
        column_type = ES_TYPE_TO_IR.get(es_type, "text")
        columns.append(
            {
                "name": full_path.replace(".", "_"),
                "type": column_type,
                "sourcePath": full_path,
            }
        )
