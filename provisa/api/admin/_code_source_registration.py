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
    from provisa.codesource.builtin import Reached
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
    reached: "Reached | None" = None,
) -> "MutationResult | None":
    """Prepare a code source being saved and record its content hash in ``mapping`` (in place).
    None when it is not a code source or it is ready; else the refusal. An OpenAPI or remote
    GraphQL source is saved as a built-in code source (REQ-2267): its code is written from the
    source as saved (``path``: its spec or endpoint; ``base_url``: its own address, None where
    it was given none) before it is prepared."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.codesource.bundle import BundleRefused
    from provisa.codesource.builtin import SAVE_CHECKED_TYPES, TABLE_WRITTEN_TYPES
    from provisa.codesource.languages import BUILTIN_RECORDED, BUILTIN_TYPES
    from provisa.codesource.source import CODE_SOURCE_TYPES, context_for, forget, prepare
    from provisa.runtime_deps.code_runtimes import RuntimeUnavailable

    # REQ-2491: a Cosmos DB, Qdrant, Neo4j or SPARQL source's code is written from its registered
    # tables where an engine attaches it (codesource.attach), never at its save: nothing is
    # written or recorded here.
    if source_type in TABLE_WRITTEN_TYPES:
        if source_type in SAVE_CHECKED_TYPES:
            return _table_written_refusal(source_id, source_type, mapping, reached)
        return None
    if source_type in BUILTIN_TYPES:
        from provisa.codesource.attach import reads_natively

        if reads_natively(state, source_type):
            # REQ-2486 (amended 2026-12-26): the engine's own in-place connector reads it, so no
            # code is written for it and none recorded (REQ-2491: Druid and Pinot on Trino).
            for recorded in BUILTIN_RECORDED:
                mapping.pop(recorded, None)
            return None
        return await _record_builtin(source_id, source_type, mapping, path, base_url, reached)
    if source_type not in CODE_SOURCE_TYPES:
        return None
    if "connector_join" in mapping:  # REQ-2221: taken at create (join_connector), never kept
        return MutationResult(
            success=False,
            message="A connector is joined when its source is created",
            code="codesource.connector_join_on_create",
            params={"source": source_id},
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


def _table_written_refusal(
    source_id: str, source_type: str, mapping: dict, reached: "Reached | None"
) -> "MutationResult | None":
    """REQ-2491: a source of a SAVE_CHECKED_TYPES type, its built-in code written from its registered
    tables where the bound engine attaches it, is refused at its save by name for what its type's
    ``connection`` refuses -- rather than found unread at the schema build. On an engine reading it
    with a native connector of its own nothing is checked: it is saved as it was. Nor is a Neo4j
    or SPARQL source that does not ask to be read live, a copy with no code. No code is written
    here."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.codesource.attach import engine_attaches
    from provisa.codesource.builtin import module_of
    from provisa.codesource.bundle import BundleRefused
    from provisa.codesource.languages import served_by_code

    if not engine_attaches(state, source_type):
        return None
    assert reached is not None  # builtin.reached_of gives one for every SAVE_CHECKED_TYPES type
    if not served_by_code(source_type, reached.hints):
        return None
    try:
        module_of(source_type).connection(
            source_id, reached.host, reached.port, reached.username, reached.password, mapping
        )
    except BundleRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


#: The code sources being pinned now, and those whose code was refused, by (org, env, source):
#: each refused one with the code it was refused for, so a later build tries it again only once
#: its code has changed.
async def _record_builtin(
    source_id: str,
    source_type: str,
    mapping: dict,
    path: str | None,
    base_url: str | None,
    reached: "Reached | None",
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
            reached=reached,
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


def _code_types() -> frozenset[str]:
    from provisa.codesource.source import CODE_SOURCE_TYPES

    return CODE_SOURCE_TYPES


async def pin_declared_code(
    org_id: str, env: str, model_db: "Database", found: list[tuple[str, str, dict]]
) -> list[str]:
    """Pin each of ``found``'s code as a save of it does (``record_code``): its code prepared and
    its content hash written into its stored mapping, so a source its configuration declared is
    saved like one saved in the UI (its image can be built, REQ-2098). One whose code is refused
    stays unpinned, logged with why; what is left when the org closes is left to its next build.
    The sources pinned."""
    import json
    import logging

    from provisa.core import model_change
    from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime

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
                    from provisa.core.repositories import source as source_repo

                    await source_repo.update_values(conn, source_id, {"mapping": mapping})
            pinned.append(source_id)
        except RuntimeNotBuilt as gone:
            # The org closed under the pin (a demo sandbox whose visitor left): the build that
            # opens it again pins what is still unpinned.
            left_to_the_next_runtime(gone, f"pinning the code of source {source_id}")
            return pinned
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
