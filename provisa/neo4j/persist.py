# Copyright (c) 2026 Kenneth Stott
# Canary: 4d1f0c2e-9b7a-4c1e-8f3d-2a6b5e7c9d10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Persist a Neo4j source and its Cypher-backed tables to the control plane (REQ-1668).

One write path for both registration surfaces — a ``neo4j`` source in the config file
(``config_loader._handle_neo4j_table``) and the admin REST router (``neo4j_router``) — so a
table registered either way is the same ``api_sources`` + ``api_endpoints`` rows, hydrated at
startup by ``api_source.loader.load_api_sources`` like every other API-backed table.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from provisa.api_source.models import ApiEndpoint, ApiSource
from provisa.api_source.persist import (
    api_columns_from_config,
    persist_api_endpoint,
    persist_api_source,
)
from provisa.core.auth_models import ApiAuthBasic

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.neo4j.source import Neo4jSourceConfig


def neo4j_auth(username: str | None, password: str | None) -> ApiAuthBasic | None:  # REQ-295
    """The login a neo4j source holds, each part as entered (a value or a ``${provider:name}``
    reference, resolved at each call). None when the source gives neither part."""
    if not username and not password:
        return None
    return ApiAuthBasic(username=username or "", password=password or "")


def neo4j_config_from_source(
    *,
    source_id: str,
    host: str,
    port: int,
    database: str,
    base_url: str | None,
    hints: Mapping[str, str] | None,
    username: str | None,
    password: str | None,
) -> "tuple[Neo4jSourceConfig, ApiSource]":  # REQ-1668
    """The connection config and api_sources record for a ``neo4j`` Source row. ``base_url``
    (when the row carries one) is the endpoint verbatim; otherwise ``http://host:port``,
    or ``https://`` where its ``hints`` say so (:func:`provisa.neo4j.source.uses_https`).
    ``username`` and ``password``: the row's login, as held (:func:`neo4j_auth`)."""
    from provisa.neo4j.source import Neo4jSourceConfig, build_api_source, uses_https

    cfg = Neo4jSourceConfig(
        source_id=source_id,
        host=host,
        port=port,
        database=database,
        auth=neo4j_auth(username, password),
        use_https=uses_https(source_id, hints),
    )
    api_source = build_api_source(cfg)
    if base_url:
        api_source = api_source.model_copy(update={"base_url": base_url})
    return cfg, api_source


def edited_address(
    held: Mapping[str, Any], host: str, port: int, hints: dict[str, str]
) -> tuple[str | None, dict[str, str]]:  # REQ-295
    """The ``base_url`` and hints a form's save of the ``held`` row stores. The form shows a host, a
    port and whether HTTPS is used, never ``base_url``, which overrides all three: a save that
    changes any of them is the new address, so ``base_url`` goes; one that changes none keeps it."""
    from provisa.neo4j.source import USE_HTTPS, uses_https

    base_url = held["base_url"]
    if not base_url:
        return None, hints
    shown = (held["host"], held["port"], base_url.startswith("https://"))
    if (host, port, uses_https(held["id"], hints)) != shown:
        return None, hints
    return base_url, {k: v for k, v in hints.items() if k != USE_HTTPS}


async def persist_neo4j_table(  # REQ-1668
    conn: "Connection",
    *,
    source_id: str,
    host: str,
    port: int,
    database: str,
    base_url: str | None,
    hints: Mapping[str, str] | None,
    username: str | None,
    password: str | None,
    table_name: str,
    query_template: str,
    columns: list,
    ttl: int,
) -> "tuple[ApiSource, ApiEndpoint]":
    """Persist one Cypher-backed table: its source's api_sources row and its api_endpoints row.
    The ONE write both registration surfaces (config load, the registerTable mutation) call.
    The login stays on the source's own row (``api_source.loader`` reads it there) and is not
    copied into ``api_sources``.
    Returns the records so the caller can mirror them into live state."""
    from provisa.neo4j.source import build_endpoint

    cfg, api_source = neo4j_config_from_source(
        source_id=source_id,
        host=host,
        port=port,
        database=database,
        base_url=base_url,
        hints=hints,
        username=username,
        password=password,
    )
    endpoint = build_endpoint(
        cfg, table_name, query_template, api_columns_from_config(columns), ttl
    )
    await persist_api_source(conn, api_source)
    await persist_api_endpoint(conn, endpoint)
    return api_source, endpoint
