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

* ``create_drafts``: a draft term with the catalog's definition, a KIND_OF edge to each broader
  term that exists in Provisa or is created in the same call, and its provenance (the catalog and
  the time). A draft is not approved, so it goes through normal review (REQ-2144) and the Glossary
  shows it only once approved.
* ``merge``: the catalog term is recorded on a chosen existing term as its provenance, and its
  definition fills the term's only when the term has none, as an ontology import's SAME_AS does.

Before either, ``candidates`` proposes the existing terms each catalog term may duplicate, by the
ontology import's alignment (``align.propose``), so the steward can merge instead of duplicating.
The Syncing review lists them and applies the choice (``provisa.api.admin.syncing_review``).
"""

# Requirements: REQ-2247, REQ-2144

from __future__ import annotations

from collections.abc import Collection, Sequence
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


async def _named_in(conn: Connection, name: str, domains: Collection[str]) -> list[int]:
    """Every term ``name`` names for a term of ``domains``: a name is unique only within a domain
    (REQ-1591), so those of the domains, else those of no domain. With no domains, every one."""
    found = await glossary_repo.terms_named(conn, name.strip().lower())
    if not domains:
        return sorted(found)
    return sorted(
        [t for t, held in found.items() if held.intersection(domains)]
        or [t for t, held in found.items() if not held]
    )


async def create_drafts(
    conn: Connection,
    terms: Sequence[CatalogTerm],
    *,
    catalog: str,
    at: datetime,
    domains: Collection[str],
) -> dict[str, int]:
    """Create a draft term for each catalog term, by name; each its definition, its KIND_OF
    edges to the broader terms that exist in Provisa or are created here, and its provenance.

    A name a term already holds is refused (``create_abstract_term``): the steward merges
    instead. A broader term in neither place is left unlinked; it is a term of its own to accept.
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
    # Linked once all exist, so a term may be listed before its broader one.
    for term in terms:
        for name in term.broader:
            for broader_id in await _named_in(conn, name, domains):
                # Two glossaries of a catalog may use one name; a term is never its own broader one.
                if broader_id != created[term.name]:
                    await glossary_repo.add_edge(conn, created[term.name], broader_id, "KIND_OF")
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
