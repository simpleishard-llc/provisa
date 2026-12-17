# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1e8a42-7d3b-4f96-b0e2-a94d6c3f1e57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Defined tag Find terms proposes (REQ-2179, REQ-2208, amended 2026-12-16).

Every term a scan of a library document creates or matches -- its draft accepted as a new term,
or merged into one -- carries the system tag Defined, citing each section of the document that
defines the term: a section holding a passage whose own words define it (the mention's
``explicit``). A section that only uses or mentions the term is not cited: its passages stay the
term's supporting passages. A section is named as a citation names one: by its heading, or by its
page when it has none, the whole document when it has neither.

The term carries one Defined assignment, whatever the number of documents and sections: each
defining section is one citation of it, so a term matched again by another document's scan gains
that document's sections beside those it holds. An assignment a person made is kept as theirs;
the scan only adds its sections. These are proposals like any other draft: a steward accepts,
corrects, moves to another section or removes them as any tag's citations (REQ-2208).

A registered table's scan (REQ-2202) reads rows, not sections: it tags nothing.
"""

# Requirements: REQ-2179, REQ-2208

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from provisa.core.models import DEFINED_TAG, TagAssignment
from provisa.core.repositories import tag as tag_repo
from provisa.reference_library import citations

if TYPE_CHECKING:
    from provisa.core.database import Connection


def defining_places(
    document_id: int, passages: Sequence[Mapping[str, Any]]
) -> list[citations.Place]:
    """The sections of document ``document_id`` that define the term, one each, in the order the
    draft's ``passages`` first name them: those holding a passage whose words define it."""
    out: dict[str, citations.Place] = {}
    for p in passages:
        if not p.get("explicit"):
            continue
        heading = p.get("section") or None
        page = None if heading is not None else p.get("page")
        place = citations.Place(document_id, heading, page)
        out.setdefault(place.key(), place)
    return list(out.values())


def assignment(term_id: int) -> TagAssignment:
    """The term's Defined assignment."""
    return TagAssignment(tag_id=DEFINED_TAG, object_type="term", term_id=term_id)


async def tag_defined(
    conn: Connection,
    term_id: int,
    document_id: int,
    passages: Sequence[Mapping[str, Any]],
    by: str | None,
) -> list[citations.Place]:
    """Put Defined on the term, citing each section of ``document_id`` the draft's ``passages``
    show defining it (:func:`defining_places`), beside any section it cites already. Nothing when
    no section defines it. The places cited, those already cited included."""
    places = defining_places(document_id, passages)
    if not places:
        return []
    held = assignment(term_id)
    await tag_repo.propose_from_document(conn, held)
    key = held.object_key()
    cited = {
        citations.citation_key(c)
        for c in await citations.of_citer(conn, citations.TAG_ASSIGNMENT, DEFINED_TAG, key)
    }
    for place in places:
        if place.key() not in cited:
            await citations.cite(conn, citations.TAG_ASSIGNMENT, DEFINED_TAG, key, place, by)
    return places


async def defining_sections(conn: Connection, term_id: int) -> list[citations.Citation]:
    """The sections the term's Defined assignment cites, each with its state: the term's
    definition in the documents, as a steward left it."""
    return await citations.of_citer(
        conn, citations.TAG_ASSIGNMENT, DEFINED_TAG, assignment(term_id).object_key()
    )
