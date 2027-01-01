# Copyright (c) 2026 Kenneth Stott
# Canary: 9b205dde-21e3-49c5-a3b3-8c6cdeb0df56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The code directories of an org's built-in sources that are kept no longer (REQ-2267).

Each save of a built-in source may write a directory of its own, ``code/builtin/<source id>/<content
hash>`` in the org's folder (codesource/builtin.py). One is kept while an environment of the org
records its content for the source (REQ-1524). The rest go at the org's schema builds
(:func:`remove_unrecorded`), and a source's when it is deleted (:func:`remove_deleted`), with its
folder once no environment holds the source.

A save writes the directory before it records it, and another process of this server reads the model
again a moment after a save: one written, or in use here, within :data:`KEPT_FOR_S` is left to a
later build. What is removed is gone in one step, so no process finds half of it. A model that names
such code again (an older version restored) has it generated again (``builtin.restore``)."""

# Requirements: REQ-2267, REQ-1524
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.codesource.builtin import is_content_hash
from provisa.codesource.languages import BUILTIN_KIND, CONTENT_HASH

if TYPE_CHECKING:
    from provisa.core.database import Database

log = logging.getLogger(__name__)

#: How long a directory no environment records is kept after it was written or last used here.
KEPT_FOR_S = 3600.0


def _sources_dir(org_id: str) -> Path:
    from provisa.core.org_files import folder

    return folder(org_id) / "code" / BUILTIN_KIND


def _contents(source: Path) -> list[Path]:
    """The source's directories of a content. A release that kept one code per source wrote its
    files beside them (``builtin._held_as_recorded``): those go when no environment holds the
    source. None for a folder another process removed meanwhile."""
    try:
        return [d for d in source.iterdir() if is_content_hash(d.name) and d.is_dir()]
    except FileNotFoundError:
        return []


def _lately(directory: Path) -> bool:
    """Whether it was written or in use within :data:`KEPT_FOR_S`; not one another process sharing
    the org's folder removed meanwhile (:func:`_remove` passes it by)."""
    try:
        return time.time() - directory.stat().st_mtime < KEPT_FOR_S
    except FileNotFoundError:
        return False


@contextlib.contextmanager
def _left_to_a_later_build(org_id: str) -> Iterator[None]:
    """What stops a removal is logged and the code stays, for the next schema build to ask again
    (REQ-2267). An environment being made or retired has a registry row and no schema to read: its
    records unread, no code is known to be unused. The build or the deletion this follows is done,
    and serves nothing from the code."""
    try:
        yield
    except Exception:  # noqa: BLE001 -- whatever its cause, only the removal is put off
        log.exception("org %r: its unrecorded built-in code was not removed", org_id)


def used_until_now(org_id: str, source_id: str, content_hash: str) -> None:
    """The source's directory of ``content_hash`` was in use here until now: it is kept for
    :data:`KEPT_FOR_S` from now, for a process that has not read the model again yet."""
    directory = _sources_dir(org_id) / source_id / content_hash
    with contextlib.suppress(FileNotFoundError):  # none here, or another process removed it
        os.utime(directory)


async def _recorded(
    org_id: str, admin_db: Database, model_db: Database
) -> dict[str, set[str | None]]:
    """The contents each environment of the org records for each source it holds, by source. None
    among them: an environment holds it with no content recorded, as one whose code each schema
    build writes from its tables (``builtin.TABLE_WRITTEN_TYPES``)."""
    from provisa.core.env_data import _table
    from provisa.core.env_store import list_envs
    from provisa.core.environments import org_schema

    held: dict[str, set[str | None]] = {}
    environments = [env["name"] for env in await list_envs(admin_db, org_id)]
    async with model_db.acquire() as conn:
        for env in environments:
            sources = _table("sources", org_schema(org_id, env))
            rows = await conn.execute_core(
                select(sources.c.id, sources.c.mapping).where(sources.c.retired.is_(False))
            )
            for source_id, mapping in rows.fetchall():
                held.setdefault(source_id, set()).add(mapping.get(CONTENT_HASH))
    return held


def _remove(org_id: str, directories: list[Path]) -> None:
    """Remove each of ``directories``, or a file an earlier release wrote beside them."""
    from provisa.core.org_files import mkdtemp

    for directory in directories:
        aside = Path(mkdtemp("builtin-code-", org_id))
        try:
            os.rename(directory, aside / directory.name)
        except FileNotFoundError:
            continue  # another process sharing the org's folder removed it first
        finally:
            shutil.rmtree(aside)
        log.info("org %r: built-in code %s is kept no longer", org_id, directory)


async def remove_unrecorded(
    org_id: str, planes: Callable[[], tuple[Database, Database]], in_use: set[tuple[str, str]]
) -> None:
    """Remove the org's directories of code no environment records, but those of ``in_use``,
    (source, content) as this process's environments were last built with, and those written or
    used lately; none while an environment cannot be read. The records
    are read, from the platform's and the model's store as ``planes`` gives them, only where there
    is a directory they decide on."""
    root = _sources_dir(org_id)
    if not root.is_dir():
        return
    asked = [
        directory
        for source in root.iterdir()
        if source.is_dir()
        for directory in _contents(source)
        if (source.name, directory.name) not in in_use and not _lately(directory)
    ]
    if not asked:
        return
    with _left_to_a_later_build(org_id):
        recorded = await _recorded(org_id, *planes())
        gone = []
        for directory in asked:
            held = recorded.get(directory.parent.name)  # None: no environment holds the source
            if held is None or (None not in held and directory.name not in held):
                gone.append(directory)
        await asyncio.to_thread(_remove, org_id, gone)


async def remove_deleted(
    org_id: str,
    source_id: str,
    planes: Callable[[], tuple[Database, Database]],
    in_use: set[tuple[str, str]],
) -> None:
    """The source was deleted from an environment of the org: remove its directories no
    environment records, but those of ``in_use`` and those written or used lately, which another
    environment's save may be about to record; and, where no environment holds the source now, all
    else in its folder, and the folder once it is empty. What is kept goes at a later build. The
    arguments are :func:`remove_unrecorded`'s."""
    source = _sources_dir(org_id) / source_id
    if not source.is_dir():
        return
    with _left_to_a_later_build(org_id):
        held = (await _recorded(org_id, *planes())).get(source_id)
        if held is not None and None in held:
            return
        gone = [
            directory
            for directory in _contents(source)
            if (held is None or directory.name not in held)
            and (source_id, directory.name) not in in_use
            and not _lately(directory)
        ]
        if held is not None:
            await asyncio.to_thread(_remove, org_id, gone)
            return
        gone += [each for each in source.iterdir() if not is_content_hash(each.name)]
        await asyncio.to_thread(_remove, org_id, gone)
        if not any(source.iterdir()):
            source.rmdir()
