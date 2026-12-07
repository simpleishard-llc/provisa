# Copyright (c) 2026 Kenneth Stott
# Canary: 5ba575c6-05a3-4257-a9db-cdf892f15d8a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source saved (REQ-1984, REQ-1993): its code is fetched, installed and read before the
source is kept, and the content hash of what was read is recorded in its mapping. A later install
that finds other content is refused by both hashes; saving the source again is how its code is
moved on. Code that cannot be used refuses the save by name. A source a configuration declares is
pinned the same way once its environment's model is built (pin_in_background)."""

# Requirements: REQ-1984, REQ-1993
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provisa.api.admin.types import MutationResult
    from provisa.core.database import Database


async def join_connector(
    source_id: str, source_type: str, mapping: dict
) -> "MutationResult | None":
    """REQ-2221: a source created from a connector the model offers: joined to the host its
    operator runs, ``mapping`` filled in as a built source's. None when ``mapping`` names no
    connector or the join succeeded; else the refusal."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.codesource import remote_sources
    from provisa.codesource.bundle import BundleRefused

    if "connector_join" not in mapping:
        if source_type in _builtin() and mapping.get("mode") != "built":
            # REQ-2225: a built-in source type's code is its host's; it is made by joining it.
            return MutationResult(
                success=False,
                message=f"A {source_type} source is created by joining its host, from its form",
                code="codesource.builtin_join_on_create",
                params={"source": source_id, "type": source_type},
            )
        return None
    try:
        await remote_sources.join_connector(state, source_id, source_type, mapping)
    except BundleRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


async def record_code(
    source_id: str,
    source_type: str,
    mapping: dict,
    path: str | None = None,
    *,
    base_url: str | None,
) -> "MutationResult | None":
    """Prepare a code source being saved and record its content hash in ``mapping`` (in place).
    None when it is not a code source or it is ready; else the refusal. An OpenAPI or remote
    GraphQL source is saved as a built-in code source (REQ-2267): its code is written from the
    source as saved (``path``: its spec or endpoint; ``base_url``: its own address, None where
    it was given none) before it is prepared."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.codesource import remote_sources
    from provisa.codesource.bundle import BundleRefused
    from provisa.codesource.languages import BUILTIN_TYPES
    from provisa.codesource.source import CODE_SOURCE_TYPES, context_for, forget, prepare
    from provisa.runtime_deps.code_runtimes import RuntimeUnavailable

    if source_type in BUILTIN_TYPES:
        return await _record_builtin(source_id, source_type, mapping, path, base_url)
    if source_type not in CODE_SOURCE_TYPES:
        return None
    if "connector_join" in mapping:  # REQ-2221: taken at create (join_connector), never kept
        return MutationResult(
            success=False,
            message="A connector is joined when its source is created",
            code="codesource.connector_join_on_create",
            params={"source": source_id},
        )
    if mapping.get("org_defaults"):
        try:  # REQ-2225: a source's own cluster, edited, is held to what a join holds it to
            remote_sources.check_stood_in(mapping["org_defaults"], mapping.get("settings"))
        except BundleRefused as refused:
            return MutationResult(
                success=False, message=str(refused), code=refused.code, params=refused.params
            )
    forget(source_id)  # whatever was prepared for an earlier save of it
    if mapping.get("mode") != "built":
        mapping.pop("content_hash", None)  # pinned afresh: the code as it is now
    # REQ-2098: a built source's code runs on its remote host and is not read here; it keeps the
    # hash it is pinned to, which only a re-pin (or going back to dev) changes.
    try:
        ready = await prepare(source_id, source_type, mapping, await context_for(state))
    except BundleRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    except RuntimeUnavailable as missing:
        return MutationResult(
            success=False,
            message=str(missing),
            code="codesource.runtime_unavailable",
            params={"reason": str(missing)},
        )
    if (mapping.get("code") or {}).get("kind") == "directory":
        return None  # REQ-2121: read where it is, never pinned
    mapping["content_hash"] = ready.content_hash
    return None


#: The code sources being pinned now, and those whose code was refused, by (org, env, source):
#: each refused one with the code it was refused for, so a later build tries it again only once
#: its code has changed.
async def _record_builtin(
    source_id: str, source_type: str, mapping: dict, path: str | None, base_url: str | None
) -> "MutationResult | None":
    """REQ-2267: the built-in's code written for the source being saved, its kind, declared
    secrets and content hash recorded in ``mapping`` (in place), and the code read as the runtime
    reads it. None when it is ready; else the refusal, by name."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.codesource import builtin
    from provisa.codesource.bundle import BundleRefused
    from provisa.codesource.source import context_for, forget, prepare

    forget(source_id)  # whatever was prepared for an earlier save of it
    try:
        ctx = await context_for(state)
        await builtin.write(
            source_id,
            source_type,
            mapping,
            path,
            ctx,
            state.config.graphql_remote,
            base_url=base_url,
        )
        await prepare(source_id, source_type, mapping, ctx)
    except BundleRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


_pinning: set[tuple[str, str, str]] = set()
_refused: dict[tuple[str, str, str], str] = {}


def unpinned(sources: dict[str, dict]) -> list[tuple[str, str, dict]]:
    """The code sources among an environment's ``sources`` (id: row) whose code no save pinned:
    those its configuration declared, written to the model with no content hash."""
    return [
        (source_id, row["type"], dict(row.get("mapping") or {}))
        for source_id, row in sources.items()
        if row.get("type") in _code_types()
        and not (row.get("mapping") or {}).get("content_hash")
        and ((row.get("mapping") or {}).get("code") or {}).get("kind") != "directory"
    ]


def _builtin() -> frozenset[str]:
    from provisa.core.models import BUILTIN_CONNECTORS

    return BUILTIN_CONNECTORS


def _code_types() -> frozenset[str]:
    from provisa.codesource.source import CODE_SOURCE_TYPES

    return CODE_SOURCE_TYPES


async def pin_declared_code(
    org_id: str, env: str, model_db: "Database", found: list[tuple[str, str, dict]]
) -> list[str]:
    """Pin each of ``found``'s code as a save of it does (``record_code``): its code prepared and
    its content hash written into its stored mapping, so a source its configuration declared is
    saved like one saved in the UI (its image can be built, REQ-2098). One whose code is refused
    stays unpinned, logged with why. The sources pinned."""
    import json
    import logging

    from sqlalchemy import update

    from provisa.core import model_change
    from provisa.core.schema_org import sources

    log = logging.getLogger(__name__)
    pinned = []
    for source_id, source_type, mapping in found:
        key = (org_id, env, source_id)
        code = json.dumps(mapping.get("code"), sort_keys=True)
        if key in _pinning or _refused.get(key) == code:
            continue
        _pinning.add(key)
        try:
            # The pinned are CODE_SOURCE_TYPES (unpinned): languages and OData, none of them
            # called at an address of its own, which only an OpenAPI source has.
            refusal = await record_code(source_id, source_type, mapping, base_url=None)
            if refusal is not None:
                _refused[key] = code
                log.warning(
                    "code source %s of %s is not pinned: %s", source_id, org_id, refusal.message
                )
                continue
            _refused.pop(key, None)
            async with model_change.scope(f"pin the code of source {source_id}"):
                async with model_db.acquire() as conn:
                    await conn.execute_core(
                        update(sources).where(sources.c.id == source_id).values(mapping=mapping)
                    )
            pinned.append(source_id)
        finally:
            _pinning.discard(key)
    return pinned


def pin_in_background(org_id: str, env: str, model_db: "Database", rows: dict[str, dict]) -> None:
    """After an environment's model is built: pin, in the background, the code its configuration
    declared with no content hash. Preparing code installs it, which no build waits for."""
    from provisa.core import process_mode
    from provisa.core.connection_loop import spawn_background

    found = unpinned(rows)
    if found and process_mode.runs_background_work():
        spawn_background(pin_declared_code(org_id, env, model_db, found), name="pin-declared-code")
