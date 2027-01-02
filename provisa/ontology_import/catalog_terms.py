# Copyright (c) 2026 Kenneth Stott
# Canary: 7d41c0b2-5e9a-4f3c-a8d6-2b17e94f0c55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Terms sourced from a catalog's business glossary (REQ-2247, TERMS SOURCED FROM CATALOGS).

A catalog term (``CatalogTerm``, read by a ``CatalogReader``'s ``list_glossary``) becomes a Provisa term
in one of two ways, the steward's choice:

* ``create_drafts``: a draft term with the catalog's definition and its provenance (the catalog and
  the time). A draft is not approved, so it goes through normal review (REQ-2144) and the Glossary
  shows it only once approved.
* ``merge``: the catalog term is recorded on a chosen existing term as its provenance, and its
  definition fills the term's only when the term has none, as an ontology import's SAME_AS does.

After either, ``link_broader`` adds the KIND_OF edges of the catalog's hierarchy, each when the
second of its two terms is taken, whichever that is.

Before either, ``candidates`` proposes the existing terms each catalog term may duplicate, by the
ontology import's alignment (``align.propose``), so the steward can merge instead of duplicating.
The Syncing review lists them and applies the choice (``provisa.api.admin.syncing_review``).
"""

# Requirements: REQ-2247, REQ-2144

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from provisa.api.catalog_import.reader import CatalogTerm
from provisa.core.repositories import glossary as glossary_repo
from provisa.ontology_import import align
from provisa.ontology_import.parse import CLASS, CONCEPT, PROPERTY, Item

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _role(term: dict) -> str:
    if term["table_count"]:
        return CLASS
    return PROPERTY if term["ref_count"] else CONCEPT


def _in_service(rows: Sequence[dict]) -> list[align.Term]:
    return [
        align.Term(t["id"], t["name"], _role(t), t["iri"])
        for t in rows
        if t["status"] not in ("deprecated", "retired")
    ]


async def terms_in_service(conn: Connection, *, domains: frozenset[str] | None) -> list[align.Term]:
    """The terms a catalog term is compared with: those readable in ``domains`` (None: every
    term) that are neither deprecated nor retired."""
    return _in_service(await glossary_repo.list_terms(conn, domains=domains))


def matches(
    catalog_terms: Sequence[CatalogTerm], terms: Sequence[align.Term]
) -> list[align.Proposal]:
    """The existing terms each catalog term may duplicate, strongest first: the ontology import's
    alignments of a concept with the glossary's terms in service. A proposal's ``item`` is the
    catalog term's place in ``catalog_terms``."""
    items = [
        Item(name=t.name, kind=CONCEPT, keys=[], definition=t.definition) for t in catalog_terms
    ]
    return align.propose(items, [], terms)


@dataclass(frozen=True)
class Match:
    """An existing term proposed for a catalog term, and how the two are aligned."""

    term_id: int
    name: str
    rel_type: str


@dataclass(frozen=True)
class Candidate:
    """A catalog term with the existing terms it may duplicate, strongest first, and whether a
    term of the domains it would join already holds its name, so it cannot be a draft of its own."""

    term: CatalogTerm
    matches: tuple[Match, ...]
    name_taken: bool

    @property
    def duplicates(self) -> str | None:
        """The existing term it is likely the same as: the one aligned as the same term or a
        synonym, else the holder of its name; None when it is likely a term Provisa lacks."""
        for match in self.matches:
            if match.rel_type in (align.SAME_AS, "SYNONYM_OF"):
                return match.name
        return term_name(self.term) if self.name_taken else None


def term_name(term: CatalogTerm) -> str:
    """The name ``term`` has as a Provisa term, which is lowercase (REQ-1844)."""
    return term.name.strip().lower()


async def candidates(
    conn: Connection, terms: Sequence[CatalogTerm], *, domains: Collection[str]
) -> list[Candidate]:
    """``terms`` each with its proposed matches among the terms readable in ``domains``."""
    if not terms:
        return []
    scope = frozenset(domains)
    rows = await glossary_repo.list_terms(conn, domains=scope)
    names = {t["id"]: t["name"] for t in rows}
    # The rule of glossary.name_taken, read once for the whole list: a name is held in a shared
    # domain, or by a term of no domain, which reaches every one.
    taken = {t["name"] for t in rows if not t["domains"] or scope.intersection(t["domains"])}
    found: list[list[Match]] = [[] for _ in terms]
    for proposal in matches(terms, _in_service(rows)):
        assert proposal.term_id is not None, "only an ontology's own edges relate two items"
        found[proposal.item].append(
            Match(proposal.term_id, names[proposal.term_id], proposal.rel_type)
        )
    return [
        Candidate(term, tuple(aligned), term_name(term) in taken)
        for term, aligned in zip(terms, found, strict=True)
    ]


async def create_drafts(
    conn: Connection,
    terms: Sequence[CatalogTerm],
    *,
    catalog: str,
    at: datetime,
    domains: Collection[str],
) -> dict[str, int]:
    """Create a draft term for each catalog term, by name; each its definition and its provenance.

    A name a term already holds is refused (``create_abstract_term``): the steward merges
    instead. Its broader terms are linked by :func:`link_broader`.
    """
    created: dict[str, int] = {}
    for term in terms:
        term_id = await glossary_repo.create_abstract_term(
            conn, term.name, definition=term.definition, domains=set(domains)
        )
        created[term.name] = term_id
        await glossary_repo.add_term_source(
            conn, term_id, catalog=catalog, catalog_ref=term.ref, at=at
        )
    return created


async def merge(
    conn: Connection, term: CatalogTerm, into: int, *, catalog: str, at: datetime
) -> None:
    """Merge the catalog term into the existing term ``into``: its provenance is recorded there,
    and its definition fills the term's only when the term has none."""
    found = await glossary_repo.get_term(conn, into)
    if found is None:
        raise glossary_repo.TermNotFound(f"term {into} not found")
    if term.definition and not (found["definition"] or "").strip():
        await glossary_repo.set_definition(conn, into, term.definition)
    await glossary_repo.add_term_source(conn, into, catalog=catalog, catalog_ref=term.ref, at=at)


@dataclass(frozen=True)
class Hierarchy:
    """A catalog's whole glossary hierarchy, by the catalog's ids: each (narrower, broader) pair,
    and the Provisa term each term Provisa itself published there is, which is never taken."""

    pairs: frozenset[tuple[str, str]]
    published: Mapping[str, int]

    @classmethod
    def of(cls, terms: Sequence[CatalogTerm], published: Mapping[str, int]) -> Hierarchy:
        return cls(frozenset((t.ref, b.ref) for t in terms for b in t.broader), published)


async def link_broader(
    conn: Connection, hierarchy: Hierarchy, *, catalog: str, taken: Collection[str]
) -> None:
    """Add the KIND_OF edge of every pair of ``hierarchy`` that the ``taken`` catalog terms, just
    made drafts or merged, complete: both its terms are now in Provisa. Which Provisa term each is
    comes from the record of what it became, never from its name.

    A catalog term is taken once, so a pair is linked once, and a link a person removed afterwards
    stays removed. So does one removed between the same two terms that an earlier pair linked (two
    broader terms merged into one), and one a steward rejected. A retired term is linked to
    nothing."""
    statuses = await glossary_repo.term_statuses(conn)
    became = {
        ref: term_id
        for ref, term_id in {
            **hierarchy.published,
            **await glossary_repo.terms_from_catalog(conn, catalog),
        }.items()
        if statuses.get(term_id) not in (None, "retired")
    }
    completed: set[tuple[int, int]] = set()
    earlier: set[tuple[int, int]] = set()
    for narrower, broader in hierarchy.pairs:
        if narrower in became and broader in became:
            into = completed if narrower in taken or broader in taken else earlier
            into.add((became[narrower], became[broader]))
    for narrower_id, broader_id in sorted(completed - earlier):
        # Both may have been merged into one term, which is never its own broader one.
        if narrower_id != broader_id and not await glossary_repo.edge_rejected(
            conn, narrower_id, broader_id, "KIND_OF"
        ):
            await glossary_repo.add_edge(conn, narrower_id, broader_id, "KIND_OF")
