# Copyright (c) 2026 Kenneth Stott
# Canary: 8d0f3b61-4c7e-4a92-b5d8-e17c26f9a340
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 13: which texts are an entity's documents, and the MENTIONS types their mentions
are served under.

ANY ROW MENTIONS (rule 13, amended 2026-12-26). A row whose text was scanned mentions what the
text names, whether or not the row is an entity's: its table is related by MENTIONS to the hub of
each entity its texts name, and that hub back to it, through the domain's link table, which holds
each mention by its text (:func:`text_mentions`, ``served.mention_relationships``). What follows
is what a document adds: the same mention as an edge between two entities.

DOCUMENTS. A document is an entity like any other, grounded on the table that holds it. A scanned
text column (:mod:`provisa.entities.text.scope`) is the text of a document where each of its rows
resolves to one: its own table holds a grounding that does (``edge_derivation.ROW_ROLES``), or it
is a domain's library sections table and the domain's library documents table holds one, each
section naming its document by ``document_id``.

TYPES. MENTIONS is reserved: a text scan states it, never a table relationship. It
relates each document entity to each entity its texts were found to mention
(``entity_text_edges``, the model's record of a scan), so a pair of entities is served once a
mention between them is found. The edges themselves are built with the declared ones
(``graph.mention_statements``).
"""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.schema_org import entity_text_edges
from provisa.entities.edge_derivation import ROW_ROLES, row_key_columns
from provisa.entities.graph import MENTIONS, EdgeType
from provisa.entities.reading import once
from provisa.entities.text.patterns import ENTITY

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.text.scope import ScanTarget

#: The columns a section names its document by, and a document is keyed by (``domain_tables``).
SECTION_DOCUMENT = "document_id"
DOCUMENT_KEY = ("id",)


@once
async def text_mentions(conn: "Connection") -> list[dict]:
    """Each scanned text column and an entity the last scans found named in it: what
    ``served.mention_relationships`` relates."""
    from provisa.entities.text.scope import load_targets

    targets = await load_targets(conn)
    if not targets:
        return []
    mentioned = await _mentioned(conn)
    return [
        {
            "table_id": t.table_id,
            "table_name": t.table_name,
            "domain_id": t.domain_id,
            "column_name": t.column_name,
            "source_ref": t.source_ref,
            "entity": entity,
        }
        for t in targets
        for entity in sorted(mentioned.get((t.table_id, t.column_name), ()))
    ]


def documents_of(targets: Iterable[ScanTarget], sources: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Each scan target and the entity its rows' documents are (one per entity), with how a row of
    the text's table keys its document: ``row_columns`` standing for the key of ``row_table``.
    ``sources`` are ``groundings.entity_sources`` rows."""
    from provisa.reference_library.domain_tables import DOCUMENTS, table_name

    resolving = [s for s in sources if s["role"] in ROW_ROLES]
    out: list[dict] = []
    for t in targets:
        held = {
            "table_id": t.table_id,
            "source_id": t.source_id,
            "schema_name": t.schema_name,
            "table_name": t.table_name,
            "domain_id": t.domain_id,
            "column_name": t.column_name,
        }
        for entity in sorted({s["entity"] for s in resolving if s["table_id"] == t.table_id}):
            out.append(
                {
                    **held,
                    "row_entity": entity,
                    "row_table": t.table_name,
                    "row_columns": row_key_columns(resolving, entity, t.table_id),
                }
            )
        if not t.sections:
            continue
        library = table_name(DOCUMENTS, t.domain_id)
        for entity in sorted(
            {
                s["entity"]
                for s in resolving
                if s["domain_id"] == t.domain_id
                and s["table_name"] == library
                and tuple(s["key_columns"]) == DOCUMENT_KEY
            }
        ):
            out.append(
                {
                    **held,
                    "row_entity": entity,
                    "row_table": library,
                    "row_columns": (SECTION_DOCUMENT,),
                }
            )
    return out


async def document_texts(
    conn: "Connection", sources: Iterable[Mapping[str, Any]] | None = None
) -> list[dict]:
    """Every scanned text column of an entity's documents (:func:`documents_of`)."""
    from provisa.entities.groundings import entity_sources
    from provisa.entities.text.scope import load_targets

    targets = await load_targets(conn)
    if not targets:
        return []
    return documents_of(targets, await entity_sources(conn) if sources is None else sources)


def mention_rows(
    documents: Iterable[Mapping[str, Any]], mentioned: Mapping[tuple[int, str], Iterable[str]]
) -> list[dict]:
    """What the schema build serves MENTIONS edges by, in a stating relationship's shape
    (``edge_derivation.stating_rows``): one row per document text and entity ``mentioned`` in it
    (by its table id and column)."""
    return [
        {
            "id": d["column_name"],
            "table_id": d["table_id"],
            "table_name": d["table_name"],
            "source_id": d["source_id"],
            "schema_name": d["schema_name"],
            "domain_id": d["domain_id"],
            "source_column": d["column_name"],
            "stated_columns": (d["column_name"],),
            "edge_type": MENTIONS,
            "from_entity": d["row_entity"],
            "to_entity": entity,
            "hierarchical": False,
            "kind_column": None,
            "origin": "mention",
            "row_entity": d["row_entity"],
            "end_entity": entity,
        }
        for d in documents
        for entity in sorted(mentioned.get((d["table_id"], d["column_name"]), ()))
    ]


async def _mentioned(conn: "Connection") -> dict[tuple[int, str], set[str]]:
    """The entities the last scans found in each text column."""
    t = entity_text_edges
    out: dict[tuple[int, str], set[str]] = {}
    for r in (
        await conn.execute_core(
            select(t.c.source_table_id, t.c.source_column, t.c.entity)
            .where(t.c.target_kind == ENTITY)
            .distinct()
        )
    ).fetchall():
        out.setdefault((r.source_table_id, r.source_column), set()).add(r.entity)
    return out


async def stating_mentions(conn: "Connection") -> list[dict]:
    """Every document text whose mentions are served as MENTIONS edges (:func:`mention_rows`)."""
    documents = await document_texts(conn)
    return mention_rows(documents, await _mentioned(conn)) if documents else []


@once
async def stating(conn: "Connection") -> list[dict]:
    """Everything that states entity edges: the table relationships
    (``edge_derivation.stating_relationships``) and the document texts."""
    from provisa.entities import edge_derivation

    return [*await edge_derivation.stating_relationships(conn), *await stating_mentions(conn)]


async def in_force(conn: "Connection") -> list[EdgeType]:
    """Every type entity edges are served under: the relationships' (``edge_derivation.in_force``)
    and MENTIONS, by its pairs of entities."""
    from provisa.entities import edge_derivation

    pairs = {(r["from_entity"], r["to_entity"]) for r in await stating_mentions(conn)}
    return [
        *await edge_derivation.in_force(conn),
        *(EdgeType(MENTIONS, f, t) for f, t in sorted(pairs)),
    ]
