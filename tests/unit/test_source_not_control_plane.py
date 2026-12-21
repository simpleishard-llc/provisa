# Copyright (c) 2026 Kenneth Stott
# Canary: 21982dc8-75a5-4059-a572-f8b3f9a72177
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source never connects to the control plane's own PostgreSQL database as the control plane's
login (REQ-2387). Config load, createSource and updateSource refuse one, naming the source; the
host aliases of one machine (localhost, 127.0.0.1, ::1, a socket directory) and the names one
address answers to (a compose service and its container) are one host. A different database or a
different login on the same host is accepted."""

# Requirements: REQ-2387

from __future__ import annotations

import contextlib
import socket
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from provisa.api.admin.types import SourceInput
from provisa.core.config_loader import (
    _validate_control_plane_sources,
    control_plane_login,
    control_plane_source_refusal,
)
from provisa.core.models import ProvisaConfig, Source, SourceType
from provisa.core.schema_org import sources
from tests.unit.test_landing_ttl_admin import _db, _mutation, _source_input

_PLANE_URL = "postgresql+psycopg://provisa:pw@localhost:5432/provisa"
# What this process resolves a name to: the compose service and its container are one address.
_ADDRESSES = {
    "postgres": "172.18.0.2",
    "provisa-postgres-1": "172.18.0.2",
    "warehouse": "172.18.0.9",
}


def _getaddrinfo(host, *_args, **_kwargs):
    if host not in _ADDRESSES:
        raise socket.gaierror(socket.EAI_NONAME, "not known")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_ADDRESSES[host], 0))]


@pytest.fixture(autouse=True)
def _plane(monkeypatch):
    """This process's control plane is ``provisa`` on localhost:5432, login ``provisa``."""
    monkeypatch.setenv("TENANT_DATABASE_URL", _PLANE_URL)
    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)


def _refusal(plane, host, *, port=5432, database="provisa", username="provisa"):
    return control_plane_source_refusal(plane, "pets", "postgresql", host, port, database, username)


_LOCAL = ("localhost", 5432, "provisa", "provisa")


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "[::1]", "LOCALHOST"])
def test_each_loopback_alias_of_the_control_plane_host_is_refused(host):
    refusal = _refusal(_LOCAL, host)
    assert refusal is not None
    assert "'pets'" in refusal


@pytest.mark.parametrize("plane_host", ["127.0.0.1", "::1", "/var/run/postgresql", None])
def test_a_control_plane_named_by_another_local_alias_is_the_same_host(plane_host):
    assert _refusal((plane_host, 5432, "provisa", "provisa"), "localhost") is not None


@pytest.mark.parametrize("host", ["postgres", "provisa-postgres-1", "172.18.0.2"])
def test_the_compose_service_its_container_and_its_address_are_one_host(host):
    assert _refusal(("postgres", 5432, "provisa", "provisa"), host) is not None


def test_a_name_that_does_not_resolve_matches_only_itself():
    plane = ("db.internal", 5432, "provisa", "provisa")
    assert _refusal(plane, "db.internal") is not None
    assert _refusal(plane, "other.internal") is None


@pytest.mark.parametrize(
    "change",
    [
        {"database": "warehouse"},
        {"username": "provisa_source"},
        {"port": 5433},
    ],
)
def test_another_database_login_or_port_on_the_same_host_is_accepted(change):
    assert _refusal(_LOCAL, "localhost", **change) is None


def test_another_host_is_accepted():
    assert _refusal(("postgres", 5432, "provisa", "provisa"), "warehouse") is None


def test_a_source_that_is_not_postgresql_is_not_judged():
    assert (
        control_plane_source_refusal(
            _LOCAL, "pets", "mysql", "localhost", 5432, "provisa", "provisa"
        )
        is None
    )


def test_references_are_resolved_before_they_are_compared(monkeypatch):
    monkeypatch.setenv("PETS_DB", "provisa")
    monkeypatch.setenv("PETS_USER", "provisa")
    assert _refusal(_LOCAL, "localhost", database="${env:PETS_DB}", username="${env:PETS_USER}")


def test_the_control_plane_is_read_from_its_url_including_a_socket_url(monkeypatch):
    assert control_plane_login() == ("localhost", 5432, "provisa", "provisa")
    monkeypatch.setenv(
        "TENANT_DATABASE_URL",
        "postgresql+psycopg://provisa@/provisa?host=/tmp/provisa-pg&port=55001",
    )
    plane = control_plane_login()
    assert plane == ("/tmp/provisa-pg", 55001, "provisa", "provisa")
    assert _refusal(plane, "127.0.0.1", port=55001) is not None


# --- config load ------------------------------------------------------------------------------


def _config(host: str, *, database: str = "provisa", username: str = "provisa") -> ProvisaConfig:
    return ProvisaConfig(
        sources=[
            Source(
                id="pets",
                type=SourceType.postgresql,
                host=host,
                port=5432,
                database=database,
                username=username,
            )
        ],
        domains=[],
        tables=[],
        roles=[],
    )


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1"])
def test_config_validation_refuses_the_control_plane_database_by_source(host):
    with pytest.raises(ValueError, match="source 'pets'.*control plane"):
        _validate_control_plane_sources(_config(host))


@pytest.mark.parametrize("change", [{"database": "warehouse"}, {"username": "provisa_source"}])
def test_config_validation_accepts_another_database_or_login(change):
    _validate_control_plane_sources(_config("localhost", **change))


@pytest.mark.asyncio
async def test_a_config_load_is_refused_and_writes_nothing(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.repositories import source as source_repo

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    raw = {
        "sources": [
            {
                "id": "pets",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": 5432,
                "database": "provisa",
                "username": "provisa",
            }
        ],
        "domains": [],
        "roles": [],
        "tables": [],
    }
    async with control_plane.org().acquire() as conn:
        with pytest.raises(ValueError, match="source 'pets'"):
            await apply_config(parse_config_dict(raw), conn)
        assert await source_repo.get(conn, "pets") is None


# --- createSource and updateSource ------------------------------------------------------------


@contextlib.asynccontextmanager
async def _no_vault():
    yield


class _Validated(Exception):
    """The source reached the connection that validates it: no refusal stopped it before."""


def _create_input(host: str, **change: Any) -> SourceInput:
    fields: dict[str, Any] = dict(
        id="pets",
        type="postgresql",
        host=host,
        port=5432,
        database="provisa",
        username="provisa",
        password="",
    )
    fields.update(change)
    return SourceInput(**fields)


async def _create(control_plane, source: SourceInput):
    async with _db(control_plane) as db:
        m, p = _mutation(db)
        add_pool = AsyncMock(side_effect=_Validated())
        with (
            p,
            patch("provisa.api.admin.capabilities.require_capability", return_value=None),
            patch("provisa.core.secrets_store.bound_to_request_org", _no_vault),
            patch("provisa.api.admin.schema_mutation._add_source_pool", add_pool),
            patch(
                "provisa.api.admin.schema_mutation._refuse_over_source_limit",
                new=AsyncMock(return_value=None),
            ),
        ):
            result = await cast(Any, m).create_source(MagicMock(), source)
        return result, add_pool


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1"])
async def test_create_source_refuses_the_control_plane_database(control_plane, host):
    result, add_pool = await _create(control_plane, _create_input(host))
    assert (result.success, result.code, result.params) == (
        False,
        "schema.source_is_control_plane",
        {"source": "pets"},
    )
    assert "'pets'" in result.message
    add_pool.assert_not_awaited()  # refused before it is connected to as that login


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"database": "warehouse"}, {"username": "provisa_source"}])
async def test_create_source_accepts_another_database_or_login(control_plane, change):
    result, add_pool = await _create(control_plane, _create_input("localhost", **change))
    add_pool.assert_awaited_once()
    assert result.code == "schema.source_connection_failed"  # _Validated, past every refusal


async def _update(control_plane, monkeypatch, source: SourceInput):
    from provisa.api.app import state

    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        m, p = _mutation(db)
        engine: Any = MagicMock()
        engine.reconcile_landed_tables = AsyncMock()
        engine.engine.unreachable_reason.return_value = None
        monkeypatch.setattr(state, "federation_engine", engine, raising=False)
        with (
            p,
            patch("provisa.api.admin.capabilities.require_capability", return_value=None),
            patch("provisa.core.secrets_store.bound_to_request_org", _no_vault),
            patch(
                "provisa.api.admin.schema_mutation._register_source_on_engine", return_value=None
            ),
            patch("provisa.api.admin.schema_mutation._rebuild_schemas", new=AsyncMock()),
        ):
            result = await cast(Any, m).update_source(MagicMock(), source)
        async with db.acquire() as conn:
            stored = (
                await conn.execute_core(
                    select(sources.c.host, sources.c.database, sources.c.username)
                )
            ).one()
        return result, tuple(stored)


def _update_input(host: str, *, database: str = "provisa", username: str = "provisa"):
    source = _source_input(change_signal="ttl", cache_ttl=60)
    source.host, source.database, source.username = host, database, username
    return source


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1"])
async def test_update_source_refuses_the_control_plane_database(control_plane, monkeypatch, host):
    result, stored = await _update(control_plane, monkeypatch, _update_input(host))
    assert (result.success, result.code, result.params) == (
        False,
        "schema.source_is_control_plane",
        {"source": "s"},
    )
    assert stored == ("h", "d", "u")  # nothing written


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"database": "warehouse"}, {"username": "provisa_source"}])
async def test_update_source_accepts_another_database_or_login(control_plane, monkeypatch, change):
    source = _update_input("localhost", **change)
    result, stored = await _update(control_plane, monkeypatch, source)
    assert result.success is True, result.message
    assert stored == ("localhost", source.database, source.username)
