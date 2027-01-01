# Copyright (c) 2026 Kenneth Stott
# Canary: 324aa99e-383f-4f17-881c-7f993a58ec52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Neo4j source builder (Phase AO).

Translates a Neo4j connection config into an ApiSource + ApiEndpoint
that the existing API source pipeline can execute.
"""

# Requirements: REQ-295, REQ-298, REQ-299

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from provisa.api_source.models import (
    ApiColumn,
    ApiColumnType,
    ApiEndpoint,
    ApiSource,
    ApiSourceType,
)
from provisa.core.auth_models import ApiAuth


#: The ``federation_hints`` key that says a neo4j source is reached over HTTPS.
USE_HTTPS = "use_https"


def uses_https(source_id: str, hints: Mapping[str, str] | None) -> bool:  # REQ-295
    """Whether the source's hints say HTTPS. Left out, it is plain http. Any value but true or
    false is refused by name: read as false, it would send the login in the clear."""
    held = (hints or {}).get(USE_HTTPS)
    if held is None:
        return False
    said = held.lower()
    if said not in ("true", "false"):
        raise ValueError(
            f"neo4j source {source_id!r}: {USE_HTTPS} must be 'true' or 'false', got {held!r}"
        )
    return said == "true"


def check_address(source_id: str, base_url: str | None, hints: Mapping[str, str] | None) -> None:
    """Refuse a source saying twice how it is reached: ``base_url`` is the endpoint verbatim, its
    scheme included, so ``use_https`` beside it could say HTTPS of an http address."""
    if uses_https(source_id, hints) and base_url:
        raise ValueError(
            f"neo4j source {source_id!r}: give {USE_HTTPS} or base_url, not both "
            "(base_url's own scheme says whether it is HTTPS)"
        )


def tx_path(database: str) -> str:
    """The transaction endpoint every table of a source on ``database`` is read at."""
    return f"/db/{database}/tx/commit"


@dataclass
class Neo4jSourceConfig:  # REQ-295
    """User-supplied Neo4j connection parameters."""

    source_id: str
    host: str
    port: int = 7474
    database: str = "neo4j"
    auth: ApiAuth | None = None
    use_https: bool = False


def build_api_source(cfg: Neo4jSourceConfig) -> ApiSource:  # REQ-295
    """Build an ApiSource record for a Neo4j instance."""
    scheme = "https" if cfg.use_https else "http"
    base_url = f"{scheme}://{cfg.host}:{cfg.port}"
    return ApiSource(
        id=cfg.source_id,
        type=ApiSourceType.neo4j,
        base_url=base_url,
        auth=cfg.auth,
    )


def build_endpoint(  # REQ-295, REQ-298, REQ-299
    cfg: Neo4jSourceConfig,
    table_name: str,
    cypher: str,
    columns: list[ApiColumn],
    ttl: int = 300,
) -> ApiEndpoint:
    """Build an ApiEndpoint for a single Neo4j table (Cypher query).

    The endpoint POSTs the transaction-API envelope ``{"statements": [{"statement": cypher}]}``
    (``body_encoding="neo4j_tx"`` in ``call_api``) to ``/db/<database>/tx/commit`` and flattens
    the ``results[].columns/data[].row`` response with ``neo4j_tabular`` — the same endpoint and
    normalizer ``preview_query`` uses, so what the steward previewed is what the served table runs.
    """
    return ApiEndpoint(
        source_id=cfg.source_id,
        path=tx_path(cfg.database),
        method="POST",
        table_name=table_name,
        columns=columns,
        ttl=ttl,
        response_root=None,
        body_encoding="neo4j_tx",
        query_template=cypher,
        response_normalizer="neo4j_tabular",
    )


def infer_columns(sample_rows: list[dict]) -> list[ApiColumn]:
    """Infer column definitions from a list of sample rows.

    Types are guessed from Python value types; unknown types default to string.
    """
    if not sample_rows:
        return []
    fields = list(sample_rows[0].keys())
    columns: list[ApiColumn] = []
    for field in fields:
        # Sample the first non-None value to guess type.
        sample_value = next((row[field] for row in sample_rows if row.get(field) is not None), None)
        if sample_value is None:
            # All sampled values are None — type cannot be inferred; default to string.
            col_type = ApiColumnType.string
        elif isinstance(sample_value, bool):
            col_type = ApiColumnType.boolean
        elif isinstance(sample_value, int):
            col_type = ApiColumnType.integer
        elif isinstance(sample_value, float):
            col_type = ApiColumnType.number
        elif isinstance(sample_value, (dict, list)):
            col_type = ApiColumnType.jsonb
        elif isinstance(sample_value, str):
            col_type = ApiColumnType.string
        elif isinstance(sample_value, (bytes, bytearray)):
            # Cypher ByteArray — no binary IR type; represent as string.
            col_type = ApiColumnType.string
        elif type(sample_value).__module__.split(".", 1)[0] == "neo4j":
            # Driver temporal (Date/Time/DateTime/Duration), spatial (Point), and Vector
            # values have no dedicated IR type; render as string.
            col_type = ApiColumnType.string
        else:
            raise ValueError(
                f"unknown sample value type for column {field!r}: {type(sample_value).__name__}"
            )
        columns.append(ApiColumn(name=field, type=col_type))
    return columns
