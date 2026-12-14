# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6b2f48-7a13-4c95-b8e7-3f1a9c5d2e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The write route of a source written through its own bundled pgwire server (REQ-1946).

A SharePoint or Salesforce source is written by the DIRECT terminal, as any other writable source
is: the statement runs on the source's driver in ``state.source_pools``. For these two types that
driver is the PostgreSQL driver connected to the source's own pgwire server
(``federation/pgwire_replica.py``), whatever engine serves the source's reads — where the engine
reads through a connector of its own (Trino), the server runs for writes alone and no read is sent
to it.

The server is started when the source is registered or loaded (:func:`start_write_server`), since
a Salesforce server describes every sObject before it listens. The pool is opened by the first
write that finds the server listening (:func:`ensure_write_pool`); a write that arrives earlier is
answered with the connector-starting error (REQ-1824), not held.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from provisa.executor.writable import has_pgwire_server_write, is_api_written

if TYPE_CHECKING:
    from provisa.api.org_runtime import SourcesRead
    from provisa.executor.pool import SourceVersions

# What the bundled server accepts: it serves one database (its password: sign_in_password).
_SERVER_DATABASE = "provisa"
_SERVER_USER = "provisa"


def start_write_server(source: Any) -> None:
    """Start ``source``'s pgwire server in the background if its type is written through one.
    A failure to start is logged under the task's name; the write that needs the server reports
    it again."""
    stype = source.type.value if hasattr(source.type, "value") else str(source.type)
    if not has_pgwire_server_write(stype):
        return
    from provisa.core.cache_ttl import NEVER_EXPIRES
    from provisa.federation.declared_replica_rows import declares_rows

    # REQ-2089: a source whose rows its config declares, landed once (TTL -1), is never contacted;
    # there is no service behind it to start a server for.
    if source.cache_ttl == NEVER_EXPIRES and declares_rows(source.id):
        return
    from provisa.core.connection_loop import spawn_background
    from provisa.federation.pgwire_replica import start_endpoint

    spawn_background(
        asyncio.to_thread(start_endpoint, source), name=f"pgwire-write-server:{source.id}"
    )


async def ensure_write_pool(state: Any, source_id: str, versions: SourcesRead | None) -> None:
    """Open the DIRECT pool a write to ``source_id`` runs on, if its type is written through its
    pgwire server and the pool is not open yet. Raises ``SourceStillStartingError`` while the
    server has not begun listening. ``versions``: the sources as the write was compiled under them
    (REQ-1914): the pool is opened to the source as they have it, or the write is refused."""
    if is_api_written(state.source_types.get(source_id)):
        # REQ-1994: a mail source's writes go through its provider's API.
        await ensure_mail_write_pool(state, source_id, versions)
        return
    if not has_pgwire_server_write(state.source_types.get(source_id)):
        return
    if await _held(state, source_id, versions):
        return
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver
    from provisa.federation.pgwire_endpoint import sign_in_password
    from provisa.federation.pgwire_replica import ensure_endpoint_for_discovery

    source = await _source(state, source_id, versions)
    ports = await asyncio.to_thread(ensure_endpoint_for_discovery, source)
    driver = PgwireServerDriver()
    await driver.connect(
        ports.pgwire_host,
        ports.pgwire_port,
        _SERVER_DATABASE,
        _SERVER_USER,
        sign_in_password(source),
    )
    await state.source_pools.add_driver(source_id, driver, "postgres", made_at=_made_at(versions))


async def _held(state: Any, source_id: str, versions: SourcesRead | None) -> bool:
    """Whether the pool holds ``source_id``'s driver. One opened as the source moved, which no
    statement is handed (REQ-1914), is removed."""
    if not state.source_pools.has(source_id):
        return False
    known = {} if versions is None else versions.runtime.source_versions_now
    if source_id not in state.source_pools.behind(known):
        return True
    await state.source_pools.remove(source_id)
    return False


async def _source(state: Any, source_id: str, versions: SourceVersions | None) -> Any:
    from provisa.federation.registry_view import registered_source

    source = await registered_source(state, source_id, versions)
    if source is None:
        raise LookupError(f"source {source_id!r} is not registered")
    return source


def _made_at(versions: SourcesRead | None) -> int:
    """The stamp of a driver made from a source :func:`_source` gave: not newer than ``versions``,
    or it was refused."""
    return 0 if versions is None else versions.read_at


async def ensure_mail_write_pool(state: Any, source_id: str, versions: SourcesRead | None) -> None:
    """Hold the write driver of mail source ``source_id`` as its DIRECT pool, if none is held.
    The driver reads the source as it stands at each write, so a changed setting (who is told
    of an event's change) applies from the next write, compiled under the model read with it."""
    if await _held(state, source_id, versions):
        return

    async def current(of: SourceVersions | None) -> Any:
        return await _source(state, source_id, of)

    stype = state.source_types.get(source_id)
    if stype == "google_workspace":
        from provisa.google_workspace.writes import write_driver
    elif stype == "microsoft_365":
        from provisa.microsoft365.writes import write_driver
    else:
        raise LookupError(f"source {source_id!r} ({stype}) is not written through its API")
    driver = write_driver(state, current, versions)
    await driver.connect("", 0, "", "", "")
    await state.source_pools.add_driver(source_id, driver, "postgres", made_at=_made_at(versions))
