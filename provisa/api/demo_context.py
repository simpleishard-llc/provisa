# Copyright (c) 2026 Kenneth Stott
# Canary: 1aefc4ec-fda2-4a8b-903b-e1b3a49ad3f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo's Context pages, filled from a fresh start (REQ-2281, REQ-2282, REQ-1858).

A configuration declares the demo's searched columns and its entities; it has no section for a
reference document. The demo's documents are files listed in a documents manifest,
``documents/documents.yaml``, with the terms and tagged objects (a table, a column, a term or an
entity) that cite them: the default demo's beside its SQLite data, a named demo's in its own folder
(REQ-1858, amended 2026-12-18), carried in its bundle and loaded into its template when the template
is prepared (provisa.api.demo_templates.documents_template). :func:`load` puts a started demo's in
the library. It then runs once, at once, what the schedulers would first run an interval later: the
entity refresh, the text scan and the embeddings. It runs after the worker reports ready, so a
start waits for none of it, and is safe to run again: every start of a demo does.
"""

# Requirements: REQ-2281, REQ-2282, REQ-1858

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The default demo's own source, whose file the documents' directory is beside.
PET_STORE_SOURCE = "pet-store-sqlite"
MANIFEST = "documents.yaml"
#: The folder of a demo holding its documents and their manifest.
DOCUMENTS = "documents"
#: What a manifest's tag names the tagged object by: the tag assignment it cites.
_TAGGED = ("column", "table", "term", "entity")


def manifest_directory(home: Path) -> Path | None:
    """The documents directory of the named demo in ``home`` (REQ-1858): its ``documents/``
    folder, when it holds a manifest; None when the demo ships no documents."""
    directory = home / DOCUMENTS
    return directory if (directory / MANIFEST).is_file() else None


def documents_directory(config: Any) -> Path | None:
    """The documents directory of the demo this deployment was started as: a named demo's own
    (:func:`manifest_directory`), else the default demo's, beside the pet store's data. None when
    this deployment is not a demo, or is one with no documents: a named demo shipping none, or a
    configuration without the pet store."""
    from provisa.core.demo import is_demo, started_demo_directory
    from provisa.core.org_files import resolve_path
    from provisa.core.secrets import resolve_secrets

    if not is_demo():
        return None
    named = started_demo_directory()
    if named is not None:
        return manifest_directory(named)
    source = next((s for s in config.sources if s.id == PET_STORE_SOURCE), None)
    if source is None:
        return None
    return Path(resolve_path(resolve_secrets(source.path))).parent / DOCUMENTS


def read_manifest(directory: Path) -> list[dict[str, Any]]:
    import yaml

    return yaml.safe_load((directory / MANIFEST).read_text(encoding="utf-8"))["documents"]


async def _in_library(
    conn: "Connection", model_db: "Database", path: Path, domains: list[str]
) -> tuple[int, bool]:
    """The library id of the document in ``path``, and whether its content was written now: added,
    or replaced when this release's file differs from the one an earlier start loaded. ``conn`` is
    from ``model_db``."""
    import hashlib

    from provisa.core.repositories import domain as domain_repo
    from provisa.reference_library import library, store

    content = library.file_content(path.name, path.read_bytes())
    held = await store.find_content(conn, hashlib.sha256(content.data).hexdigest())
    if held is not None:
        return held, False
    for document in await store.documents(conn):
        # One nobody is recorded as adding is the demo's own, of an earlier release.
        if document.source == path.name and document.added_by is None:
            await library.new_version(conn, document.id, content, model_db=model_db)
            return document.id, True
    known = {d["id"] for d in await domain_repo.list_all(conn)}
    added = await library.add(
        conn,
        content,
        source_kind=store.FILE,
        domains=library.check_domains(domains, known),
        status=store.KEPT,
        added_by=None,
        model_db=model_db,
    )
    return added, True


async def _term(conn: "Connection", entry: dict[str, Any], name: str) -> int:
    from provisa.core.repositories import glossary as glossary_repo

    term_id = await glossary_repo.resolve_reference(conn, name, near=entry["domains"])
    if term_id is None:
        raise ValueError(f"{entry['file']}: the glossary has no term {name!r}")
    return term_id


async def _table(conn: "Connection", entry: dict[str, Any], name: str) -> int:
    from provisa.core.repositories import table as table_repo

    table = await table_repo.find_by_table_name(conn, name)
    if table is None:
        raise ValueError(f"{entry['file']}: no table {name!r} is registered")
    return int(table["id"])


async def _assignment(conn: "Connection", entry: dict[str, Any], tagged: dict[str, Any]) -> Any:
    """The tag assignment a manifest's tag names: its tag on a column (``table`` and
    ``column``), a table (``table`` alone), a term (``term``) or an entity (``entity``, the term
    the entity is a property of, REQ-2281)."""
    from provisa.core.models import TagAssignment
    from provisa.entities import store as entity_store

    named = [kind for kind in _TAGGED if kind in tagged]
    if named == ["column", "table"] or named == ["table"]:
        table_id = await _table(conn, entry, tagged["table"])
        if "column" in tagged:
            return TagAssignment(
                tag_id=tagged["tag"],
                object_type="column",
                table_id=table_id,
                column_name=tagged["column"],
            )
        return TagAssignment(tag_id=tagged["tag"], object_type="table", table_id=table_id)
    if named == ["term"]:
        term_id = await _term(conn, entry, tagged["term"])
        return TagAssignment(tag_id=tagged["tag"], object_type="term", term_id=term_id)
    if named == ["entity"]:
        name = tagged["entity"]
        if await entity_store.get_entity(conn, name.strip().lower()) is None:
            raise ValueError(f"{entry['file']}: no entity {name!r} is declared")
        term_id = await _term(conn, entry, name)
        return TagAssignment(tag_id=tagged["tag"], object_type="term", term_id=term_id)
    raise ValueError(
        f"{entry['file']}: tag {tagged['tag']!r} names {', '.join(named) or 'nothing'}; a tag "
        "names a table and a column, a table, a term or an entity"
    )


async def _cite(conn: "Connection", document_id: int, entry: dict[str, Any]) -> None:
    """The entry's terms and tagged objects cite their sections of the document."""
    from provisa.core.repositories import tag as tag_repo
    from provisa.reference_library import citations

    for name, section in entry.get("terms", {}).items():
        term_id = await _term(conn, entry, name)
        place = citations.Place(document_id, section)
        await citations.cite(conn, citations.TERM, None, citations.term_key(term_id), place, None)
    for tagged in entry.get("tags", []):
        assignment = await _assignment(conn, entry, tagged)
        place = citations.Place(document_id, tagged["section"])
        await tag_repo.cite_assignment(conn, assignment, place, None)


async def load_documents(state: Any, directory: Path) -> int:
    """Put the directory's documents in the library, indexed and cited; how many were written."""
    from provisa.core import model_change
    from provisa.reference_library import domain_tables

    written = []
    async with model_change.scope("load the demo's documents"):
        async with state.model_db.acquire() as conn:
            async with conn.transaction():
                for entry in read_manifest(directory):
                    document_id, wrote = await _in_library(
                        conn, state.model_db, directory / entry["file"], entry["domains"]
                    )
                    await _cite(conn, document_id, entry)
                    if wrote:
                        written.append((document_id, entry["domains"]))
        for document_id, domains in written:
            await domain_tables.refresh_document(document_id, domains)
    return len(written)


async def _scan_text(log: logging.Logger) -> None:
    from provisa.api._entity_text import scan_now
    from provisa.entities.text.matcher import TextScanUnavailable

    try:
        log.warning("demo context: %s", await scan_now())
    except TextScanUnavailable as exc:
        # REQ-2282: spaCy and its model are an optional install. Without them no mention is
        # found in a text; search by meaning and by word does not use them.
        log.warning("demo context: no text scan: %s", exc)


async def load(log: logging.Logger) -> None:
    """Fill a started demo's Context pages; nothing to do on a deployment with no documents."""
    from provisa.api.app import state
    from provisa.entities.text.scope import load_targets
    from provisa.vector import text_runtime

    directory = documents_directory(state.config)
    if directory is None:
        return
    assert state.model_db is not None, "a started demo has its model store"
    # A search reads the embeddings table of every tagged column, and fails while one has none: of
    # no column named, the refresh makes each table and embeds nothing. The configuration's columns
    # have theirs before the documents are read, and the documents' own as soon as they are.
    nothing: frozenset[tuple[int, str]] = frozenset()
    await text_runtime.refresh_all(state, only=nothing)
    log.warning("demo context: %d documents loaded", await load_documents(state, directory))
    await text_runtime.refresh_all(state, only=nothing)
    # The entities are not built here: each entity view gets its first build after the schema
    # build that registered it (provisa/api/app.py, entities.views.first_builds).
    # Each on its own: a column whose source is down does not hold back the others.
    async with state.model_db.acquire() as conn:
        tables = sorted({t.table_id for t in await load_targets(conn)})
    for table_id in tables:
        text_runtime.start(state, table_id)
    await _scan_text(log)
