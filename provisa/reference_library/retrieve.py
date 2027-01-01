# Copyright (c) 2026 Kenneth Stott
# Canary: e473d793-c4b4-4b9d-9ae2-49ec6886e490
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The passages of the reference library that answer a question, for a role (REQ-2185, REQ-2282).

What an assistant acting for a role draws on: Polly, the MCP ``search_reference_library`` tool,
and the ontology when it drafts definitions and proposes relationships. A passage is a section of
a kept document as the role reads it in a domain's sections table (``domain_tables``): the
sections the role's rights, masks and row rules let it read, in every domain it reads. Each
passage comes with what citing it takes: the document, its section or page, and the quoted text.

The sections are searched by the one ``natural_language`` embedding mechanism (REQ-2282, amended
2026-12-02): each domain's sections body is tagged ``natural_language``, so its companion
embeddings (``provisa.vector.text_embedding``) are what the library is searched by, through the
search_text machinery (``provisa.vector.text_search``). The library keeps no passage embeddings
of its own.

:func:`retrieve` is the passages nearest the question; :func:`retrieve_with_neighbours`, what an
assistant is given, adds their neighbours within one passage budget, each passage labelled with
how it was reached (``reached``) so the assistant can weigh it and cite only what it used. Each
carries its full heading path (``path``, REQ-2389), from its document down to its section.

The library has one retrieval (ONE RETRIEVAL, NO SETTING): the glossary walk's candidates (GRAPH
RETRIEVAL) come between the passages nearest the question and the neighbours, so when the walk
reaches nothing the result is the passages nearest the question and their neighbours. The walk
(graph.py) starts from the in-service terms the question names, the terms nearest it by embedding
(terms.py) and the terms citing the passages nearest it, and each term it reaches offers the
passages it cites, labelled with its path and given its definition as context.
"""

# Requirements: REQ-2185, REQ-2282, REQ-2389

from __future__ import annotations

import logging
import math
import re
from collections.abc import Collection
from dataclasses import asdict, dataclass, fields, replace
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.reference_library import graph, store, terms
from provisa.reference_library.library import Embedder
from provisa.vector.text_embedding import vectors
from provisa.vector.text_search import NOT_READY, NotReady, of_companion, search

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterable, Mapping, Sequence
    from collections.abc import Set as AbstractSet

    from provisa.core.database import Connection
    from provisa.vector.text_embedding import Store
    from provisa.vector.text_search import ReadAsCaller, SearchColumn

log = logging.getLogger(__name__)

#: ``reached`` of a passage found by its nearness to the question.
NEAREST_QUESTION = "nearest the question"

#: The passages nearest a passage by embedding that it brings as neighbours, besides the passage
#: just before, the one just after it and the one above it.
NEAR_PER_PASSAGE = 2

#: The terms nearest the question by embedding that seed the glossary walk.
NEAREST_TERMS = 3
#: The most passages one reached term offers.
PASSAGES_PER_TERM = 2


@dataclass(frozen=True)
class Citation:
    """A passage with what citing it takes, and how it was reached: ``reached`` is
    :data:`NEAREST_QUESTION`, names the passage it neighbours ("after passage 3 in 'Client
    policy'", "above passage 3 in 'Client policy'", "near passage 3 in 'Client policy'"), or the
    glossary path to the term citing it ("via currency transaction report -> multiple transactions (part of)"). ``ordinal`` is its
    place in its document, the passage number a neighbour's label names; ``score`` its similarity
    to the question, None for a neighbour. ``path`` is where it sits, from its document down:
    "Client policy > Part A > Scope"; ``parent`` the passage number of the section above it, None
    at the top; the passages before and after it are ``ordinal`` - 1 and + 1. A glossary candidate
    carries the term it was reached for and that term's definition (``term``,
    ``term_definition``), as context beside it."""

    document_id: int
    document_title: str
    source: str
    section: str | None
    page: int | None
    quote: str
    score: float | None
    ordinal: int
    reached: str
    path: str
    parent: int | None
    term: str | None = None
    term_definition: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def readable(allowed: AbstractSet[str] | None, domains: AbstractSet[str]) -> bool:
    """May a role whose domains are ``allowed`` (None: every domain) draw on a document of
    ``domains``? A ``*`` document is the whole org's."""
    from provisa.core.glossary import readable_term

    return readable_term(allowed, domains)


# -- the sections as the caller reads them ------------------------------------------------------


def section_key(document_id: int, ordinal: int) -> str:
    """A section's id in the sections tables, and so its row key in their companion embeddings
    (``meta.library_sections``: the document id and the section's ordinal)."""
    return f"{int(document_id)}:{int(ordinal)}"


def _place(key: str) -> tuple[int, int]:
    document_id, ordinal = key.split(":", 1)
    return int(document_id), int(ordinal)


@dataclass(frozen=True)
class SectionTable:
    """One domain's sections table as the caller searches it: the search_text column of its
    ``natural_language`` body, the table and the caller's names of its key, body, heading, page,
    heading path and the section above it (None: a column the caller does not read)."""

    column: SearchColumn
    table: exp.Table
    key: str
    body: str
    heading: str | None
    page: str | None
    heading_path: str | None
    parent: str | None

    def read_tree(self, keys: Sequence[str]) -> exp.Select:
        """The caller's read of the sections of ``keys``: key, heading, page, heading path, the
        section above and body, as a tree (REQ-913): each name a quoted identifier, each key a
        literal node."""

        def named(name: str | None) -> exp.Expr:
            return exp.Null() if name is None else exp.column(name, quoted=True)

        key = named(self.key)
        listed = exp.In(
            this=exp.Cast(this=key, to=exp.DataType(this=exp.DType.TEXT)),
            expressions=[exp.Literal.string(k) for k in keys],
        )
        return exp.Select(
            expressions=[
                key.copy(),
                named(self.heading),
                named(self.page),
                named(self.heading_path),
                named(self.parent),
                named(self.body),
            ],
            from_=exp.From(this=self.table.copy()),
            where=exp.Where(this=listed),
        )


@dataclass(frozen=True)
class Section:
    """A section as the caller read it."""

    document_id: int
    ordinal: int
    heading: str | None
    page: int | None
    heading_path: str | None
    parent: str | None  # the key of the nearest section above it
    body: str

    @property
    def key(self) -> str:
        return section_key(self.document_id, self.ordinal)


class Library:
    """The sections tables a caller searches, the companion embeddings of their bodies made by
    ``model_id``, and the caller's governed read. A section several domains hold is one passage:
    its rows carry the same id and the same text, and so the same embedding. A table whose
    companion does not stand yet (it is declared in the background once the domain has sections)
    is answered without, as a text search is (REQ-2282), and its domain is named in
    :attr:`not_ready`, so an answer can say what it left out."""

    def __init__(
        self, tables: Sequence[SectionTable], store: Store, model_id: str, read: ReadAsCaller
    ) -> None:
        self.tables = list(tables)
        self._store = store
        self._model_id = model_id
        self._read = read
        self._vectors: dict[str, list[list[float]]] | None = None
        self._not_ready: set[str] = set()

    @property
    def not_ready(self) -> list[str]:
        """The domains, as the caller names them, whose sections were left out of what this
        library answered so far: their embeddings are not set up yet."""
        return sorted(self._not_ready)

    async def vectors(self) -> dict[str, list[list[float]]]:
        """Every section's embeddings in the companions of the tables searched, by section key:
        one to each chunk of its text (REQ-427), each of length one (:func:`_unit`)."""
        if self._vectors is None:
            held: dict[str, list[list[float]]] = {}
            for table in self.tables:
                companion = table.column.companion
                reading = vectors(self._store, companion, self._model_id)
                try:
                    of_table = await of_companion(self._store, companion, reading)
                except NotReady as exc:
                    self._not_ready.add(table.column.domain)
                    log.info("reference library: answered without a domain's sections: %s", exc)
                    continue
                held.update({key: [_unit(v) for v in of] for key, of in of_table.items()})
            self._vectors = held
        return self._vectors

    async def nearness(self, query: Sequence[float], keys: Iterable[str]) -> dict[str, float]:
        """How similar to ``query`` each section of ``keys`` that has embeddings is, by key: as
        its best chunk is (REQ-427)."""
        held = await self.vectors()
        asked = [_unit(query)]
        return {key: _alike(asked, held[key]) for key in keys if key in held}

    async def nearest(
        self, question: str, query: Sequence[float], k: int
    ) -> list[tuple[str, float]]:
        """The ``k`` sections best answering ``question`` (its vector ``query``), best first, by
        search_text's ranking over the tables' bodies, each with its score: read as the caller,
        so a section its row rules hide is never one of them."""
        if not self.tables:
            return []
        found = await search(
            question,
            [t.column for t in self.tables],
            [],
            k * len(self.tables),
            store=self._store,
            model_id=self._model_id,
            question_vector=query,
            read=self._read,
            # REQ-2282 KEYWORD SEARCH corrects a question of search_text, the Search page's
            # search; the library's retrieval cites passages by the question as asked.
            corrected={},
        )
        self._not_ready.update(
            n["domain"] for n in found["not_searched"] if n["reason"] == NOT_READY
        )
        failed = [n["reason"] for n in found["not_searched"] if n["reason"] != NOT_READY]
        if failed:
            # The library is one source: an answer missing a domain's sections would read as if
            # the library held none on the question.
            raise RuntimeError(f"the reference library was not searched: {failed[0]}")
        best: dict[str, float] = {}
        for hit in found["hits"]:
            key, score = str(hit["row_key"]), float(hit["score"])
            if key not in best or score > best[key]:
                best[key] = score
        ranked = sorted(best.items(), key=lambda kv: (-kv[1], _place(kv[0])))
        return ranked[:k]

    async def sections(self, keys: Collection[str]) -> dict[str, Section]:
        """The sections of ``keys`` the caller reads, by key; a key it reads in no table is
        absent."""
        wanted = sorted(set(keys))
        out: dict[str, Section] = {}
        for table in self.tables:
            todo = [k for k in wanted if k not in out]
            if not todo:
                break
            # The caller's read runs its statement through the governed pipeline as text:
            # the tree rendered once in PostgreSQL, the pipeline's client dialect.
            rows = await self._read(table.read_tree(todo).sql(dialect="postgres"))
            for key, head, at, path, parent, body in rows:
                if body is None:
                    continue
                document_id, ordinal = _place(str(key))
                out[str(key)] = Section(
                    document_id,
                    ordinal,
                    head,
                    None if at is None else int(at),
                    path,
                    parent,
                    str(body),
                )
        return out


# -- retrieval ----------------------------------------------------------------------------------


async def retrieve(
    conn: Connection,
    question: str,
    library: Library,
    embedder: Embedder,
    *,
    k: int = 5,
) -> list[Citation]:
    """The ``k`` passages nearest ``question`` among the sections ``library``'s caller reads,
    nearest first."""
    _check(question, k)
    return await _nearest(conn, question, await _embed_question(question, embedder), library, k)


async def retrieve_with_neighbours(
    conn: Connection,
    question: str,
    library: Library,
    allowed: AbstractSet[str] | None,
    embedder: Embedder,
    *,
    k: int = 5,
    budget: int | None = None,
) -> list[Citation]:
    """The ``k`` passages nearest ``question`` (:func:`retrieve`), then the glossary walk's
    candidates (:func:`_graph_candidates`) in priority order, then the neighbours of both -- the
    question's passages first, then the walk's -- within ``budget`` passages (default ``2 * k``).
    The passages nearest the question come first and are never displaced; neighbours fill the
    rest of the budget in this order: for each passage, the passage just after it in its document,
    the one just before, the one above it (its section's parent, REQ-2389), and the
    :data:`NEAR_PER_PASSAGE` passages nearest it by embedding. A passage already given is not given
    again. Only the sections the caller reads are drawn on, neighbours' included; the walk keeps to the terms a role whose domains are ``allowed`` (None:
    every domain) may read. When the walk offers nothing, the result is the passages nearest the
    question and their neighbours."""
    _check(question, k)
    if budget is None:
        budget = 2 * k
    if budget < k:
        raise ValueError(f"a budget of {budget} passages cannot hold the {k} nearest the question")
    if not library.tables:
        return []
    query = await _embed_question(question, embedder)
    hits = await _nearest(conn, question, query, library, k)
    found = await _graph_candidates(conn, question, query, hits, library, allowed, embedder)
    first = await _fill(budget, hits, _each(found))
    return await _fill(budget, first, _neighbours(conn, first, library))


def _check(question: str, k: int) -> None:
    if not question or not question.strip():
        raise ValueError("a question to search the reference library with is required")
    if k <= 0:
        raise ValueError("k must be a positive integer")


async def _embed_question(question: str, embedder: Embedder) -> list[float]:
    return list((await embedder.embed([question.strip()]))[0])


async def _documents(conn: Connection, sections: Iterable[Section]) -> dict[int, store.DocumentRow]:
    """The kept, ready documents of ``sections``, by id. A section whose document is no longer
    kept (removed since its domain's table was written) is not drawn on: assistants draw only on
    kept documents."""
    ids = sorted({s.document_id for s in sections})
    if not ids:
        return {}
    return {d.id: d for d in await store.documents(conn, ids=ids, status=store.KEPT, ready=True)}


async def _citations(
    conn: Connection,
    sections: Mapping[str, Section],
    ranked: Sequence[tuple[str, float | None, str]],
) -> list[Citation]:
    """A citation of each of ``ranked`` (section key, score, how it was reached) the caller read
    in ``sections`` and whose document is kept, in order."""
    documents = await _documents(conn, sections.values())
    out = []
    for key, score, reached in ranked:
        section = sections.get(key)
        if section is None or section.document_id not in documents:
            continue
        out.append(_citation(documents[section.document_id], section, score, reached))
    return out


async def _nearest(
    conn: Connection, question: str, query: Sequence[float], library: Library, k: int
) -> list[Citation]:
    ranked = await library.nearest(question.strip(), query, k)
    sections = await library.sections([key for key, _ in ranked])
    return await _citations(
        conn, sections, [(key, round(score, 4), NEAREST_QUESTION) for key, score in ranked]
    )


# -- the glossary walk's candidates (GRAPH RETRIEVAL) -------------------------------------------


def named_terms(question: str, candidates: Mapping[int, terms.Term]) -> list[int]:
    """The terms of ``candidates`` whose name the question uses, as a whole phrase in any case,
    singular or plural, in the order the question names them."""
    found: list[tuple[int, int, int]] = []
    for term in candidates.values():
        words = term.name.strip()
        if not words:
            continue
        pattern = r"(?<![\w])" + r"\s+".join(map(re.escape, words.split())) + r"(?:e?s)?(?![\w])"
        match = re.search(pattern, question, flags=re.IGNORECASE)
        if match is not None:
            found.append((match.start(), -len(words), term.id))
    return [term_id for _, _, term_id in sorted(found)]


async def _readable_terms(
    conn: Connection, allowed: AbstractSet[str] | None
) -> dict[int, terms.Term]:
    """The in-service terms a role whose domains are ``allowed`` may read, by id."""
    from provisa.core.glossary import readable_term
    from provisa.core.repositories.glossary import term_domains

    scope = await term_domains(conn)
    return {
        t.id: t
        for t in (await terms.in_service(conn)).values()
        if readable_term(allowed, frozenset(scope.get(t.id, ())))
    }


async def _cited_sections(conn: Connection, document_ids: Collection[int]) -> dict[int, list[str]]:
    """Each term's citations among ``document_ids``, as the sections holding the passages it
    cites (terms.citations), in document and section order. A citation of a passage its document
    no longer holds (its content was replaced since) names no section."""
    cited = await terms.citations(conn, document_ids)
    if not cited:
        return {}
    sections = await store.passage_sections(conn, document_ids)
    out: dict[int, list[str]] = {}
    for term_id, keys in cited.items():
        held = sorted({sections[key] for key in keys if key in sections})
        out[term_id] = [section_key(d, o) for d, o in held]
    return out


async def _graph_candidates(
    conn: Connection,
    question: str,
    query: Sequence[float],
    hits: Sequence[Citation],
    library: Library,
    allowed: AbstractSet[str] | None,
    embedder: Embedder,
) -> list[Citation]:
    """The glossary walk's candidates, in priority order. The walk is seeded by the terms the
    question names, then the :data:`NEAREST_TERMS` nearest it by embedding, then the terms citing
    ``hits``; it reaches terms over the relationships between terms the role may read
    (graph.walk), and each term reached offers up to :data:`PASSAGES_PER_TERM` of the sections
    holding passages it cites that the caller reads, the nearest the question first, a section
    already given or offered skipped. Each is labelled with the term's path and carries the term's
    definition. Every in-service term's embedding is brought up to date first (terms.refresh)."""
    from provisa.core.repositories.glossary import term_edges

    await terms.refresh(conn, await terms.in_service(conn), embedder)
    readable = await _readable_terms(conn, allowed)
    if not readable:
        return []
    held = await library.vectors()
    cited = await _cited_sections(conn, sorted({_place(key)[0] for key in held}))
    citing: dict[str, list[int]] = {}
    for term_id, keys in cited.items():
        for key in keys:
            citing.setdefault(key, []).append(term_id)

    seeds = named_terms(question, readable)
    seeds += [t for t, _ in await terms.nearest_terms(conn, query, readable, NEAREST_TERMS)]
    for hit in hits:
        seeds += [
            t for t in citing.get(section_key(hit.document_id, hit.ordinal), ()) if t in readable
        ]
    reached = graph.walk(seeds, await term_edges(conn), readable)

    offered = {key for r in reached for key in cited.get(r.term_id, ()) if key in held}
    scores = await library.nearness(query, offered)
    sections = await library.sections(offered)
    documents = await _documents(conn, sections.values())
    names = {t: readable[t].name for t in readable}
    given = {section_key(c.document_id, c.ordinal) for c in hits}
    out: list[Citation] = []
    for r in reached:
        own = sorted(
            (
                key
                for key in cited.get(r.term_id, ())
                if key in sections and key not in given and sections[key].document_id in documents
            ),
            key=lambda key: (-scores[key], _place(key)),
        )[:PASSAGES_PER_TERM]
        term = readable[r.term_id]
        for key in own:
            given.add(key)
            section = sections[key]
            found = _citation(
                documents[section.document_id],
                section,
                round(scores[key], 4),
                graph.label(r, names),
            )
            out.append(replace(found, term=term.name, term_definition=term.definition))
    return out


async def _each(found: Sequence[Citation]) -> AsyncGenerator[Citation, None]:
    for citation in found:
        yield citation


def _citation(
    document: store.DocumentRow, section: Section, score: float | None, reached: str
) -> Citation:
    return Citation(
        document_id=section.document_id,
        document_title=document.title,
        source=document.source,
        section=section.heading,
        page=section.page,
        quote=section.body,
        score=score,
        ordinal=section.ordinal,
        reached=reached,
        path=store.path_in_document(document.title, section.heading_path),
        parent=None if section.parent is None else _place(section.parent)[1],
    )


def _named(citation: Citation) -> str:
    """How a neighbour's label names the passage it neighbours."""
    return f"passage {citation.ordinal} in {citation.document_title!r}"


def _unit(vector: Sequence[float]) -> list[float]:
    """``vector`` at length one; a zero vector as it is, alike to none."""
    length = math.hypot(*vector)
    return [v / length for v in vector] if length else list(vector)


def _alike(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]]) -> float:  # REQ-427
    """How alike two texts are by their chunks' vectors (:func:`_unit`): the cosine similarity of
    their two most alike chunks."""
    return max(math.sumprod(x, y) for x in a for y in b)


async def _near(library: Library, key: str, k: int) -> list[str]:
    """The ``k`` sections nearest section ``key`` by embedding, nearest first, itself left out."""
    held = await library.vectors()
    seed = held.get(key)
    if seed is None:
        return []
    others = sorted(
        ((_alike(seed, v), _place(other), other) for other, v in held.items() if other != key),
        key=lambda t: (-t[0], t[1]),
    )
    return [other for _, _, other in others[:k]]


async def _neighbours(
    conn: Connection, seeds: Iterable[Citation], library: Library
) -> AsyncGenerator[Citation, None]:
    """The neighbours of ``seeds``, in :func:`retrieve_with_neighbours`' order, each read only
    when the budget still has room for it."""
    for seed in seeds:
        after = section_key(seed.document_id, seed.ordinal + 1)
        before = section_key(seed.document_id, seed.ordinal - 1)
        near = await _near(library, section_key(seed.document_id, seed.ordinal), NEAR_PER_PASSAGE)
        ranked = [(after, None, f"after {_named(seed)}")]
        if seed.ordinal > 0:
            ranked.append((before, None, f"before {_named(seed)}"))
        if seed.parent is not None and seed.parent != seed.ordinal - 1:
            above = section_key(seed.document_id, seed.parent)
            ranked.append((above, None, f"above {_named(seed)}"))
        ranked += [(key, None, f"near {_named(seed)}") for key in near]
        sections = await library.sections([key for key, _, _ in ranked])
        for citation in await _citations(conn, sections, ranked):
            yield citation


async def _fill(
    budget: int, first: Sequence[Citation], candidates: AsyncGenerator[Citation, None]
) -> list[Citation]:
    """``first``, then ``candidates`` in order until ``budget`` passages are held, a passage
    already held skipped."""
    held = {(c.document_id, c.ordinal): c for c in first}
    if len(held) < budget:
        async for candidate in candidates:
            held.setdefault((candidate.document_id, candidate.ordinal), candidate)
            if len(held) >= budget:
                break
    await candidates.aclose()
    return list(held.values())


async def org_embedder(state: Any) -> Embedder:
    """The org's vector model (the first enabled one its AI Models settings list), embedding what
    it is given redacted as everything Provisa sends out is (provisa.security.redaction)."""
    from provisa.api.mcp.tools import resolve_embedding_model
    from provisa.core.request_context import current_org
    from provisa.security.redaction import client_redact
    from provisa.vector.providers import get_provider

    model = await resolve_embedding_model(state, purpose="the reference library")
    provider = get_provider(model.provider)
    org_id = current_org.get()

    async def embed(texts: list[str]) -> list[list[float]]:
        return await provider.embed([client_redact(t, org_id) for t in texts], model)

    return Embedder(model=model.id, embed=embed)


def role_domains(state: Any, role: str) -> frozenset[str] | None:
    """The domains ``role`` reads (None: every domain), as the glossary's agents read them."""
    from provisa.core.env_authority import domains_within
    from provisa.security.rights import domain_access_for_claims

    return domains_within(sorted(domain_access_for_claims([role], state.roles)))


async def caller_library(state: Any, role: str, model_id: str) -> Library:
    """The sections tables ``role`` searches (provisa.vector.text_runtime.searchable, the domains'
    library sections tables only), read as ``role``, their companions made by ``model_id``."""
    from provisa.vector.text_runtime import caller_read, companion_store, searchable

    columns, _skipped = await searchable(state, role, sections_only=True)
    ctx = state.contexts[role]
    names = ctx.physical_to_sql
    tables = [
        SectionTable(
            column=c.column,
            table=exp.table_(c.column.table, db=c.column.domain, quoted=True),
            # searchable admits a table only when the caller reads its key plainly: the sections
            # table's key is its id (domain_tables.SECTION_COLUMNS).
            key=names[(c.meta.table_id, "id")],
            body=c.column.column,
            heading=names.get((c.meta.table_id, "heading")),
            page=names.get((c.meta.table_id, "page")),
            heading_path=names.get((c.meta.table_id, "heading_path")),
            parent=names.get((c.meta.table_id, "parent_id")),
        )
        for c in columns
    ]
    return Library(tables, companion_store(state), model_id, caller_read(state, role))


#: The columns a library answer's row adds to a passage's (:class:`Citation`): a passage leaves
#: both None; a domain left out of the answer fills ``domain`` (its name as the caller reads it)
#: and ``not_searched`` (why), every passage column None.
LEFT_OUT_COLUMNS = ("domain", "not_searched")


def as_rows(found: Sequence[Citation], not_ready: Sequence[str]) -> list[dict]:
    """A library answer as ``provisa.search_reference_library``'s rows: each passage, then each
    domain whose embeddings are not set up yet, so an assistant can tell the person what the
    answer left out."""
    passages = [{**c.as_dict(), **dict.fromkeys(LEFT_OUT_COLUMNS)} for c in found]
    empty = dict.fromkeys(f.name for f in fields(Citation))
    left_out = [{**empty, "domain": d, "not_searched": NOT_READY} for d in not_ready]
    return passages + left_out


def from_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, list[dict]]:
    """``provisa.search_reference_library``'s rows back as an assistant's tool answers them: the
    ``passages``, and the domains ``not_searched`` with why."""
    passages, left_out = [], []
    for r in rows:
        if r["not_searched"] is None:
            passages.append({k: v for k, v in r.items() if k not in LEFT_OUT_COLUMNS})
        else:
            left_out.append({"domain": r["domain"], "reason": r["not_searched"]})
    return {"passages": passages, "not_searched": left_out}


async def search_for_role(state: Any, role: str, question: str, k: int = 5) -> list[dict]:
    """:func:`retrieve_with_neighbours` for ``role`` in the bound org, as an assistant's tool
    answers: the ``k`` passages nearest the question, and up to as many again of the glossary
    walk's candidates and neighbours, then the domains left out (:func:`as_rows`)."""
    from provisa.security.selected_domains import narrowed, wildcard_narrowed

    embedder = await org_embedder(state)
    library = await caller_library(state, role, embedder.model)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        # REQ-2253: an AI-assisted call draws only on the selected domains' sections (searchable
        # admits only them) and walks only their terms. REQ-2376: a search is a wildcard, so the
        # walk reaches only the domain filter's selection (searchable narrows the sections too).
        reach = wildcard_narrowed(narrowed(role_domains(state, role)))
        found = await retrieve_with_neighbours(conn, question, library, reach, embedder, k=k)
    return as_rows(found, library.not_ready)
