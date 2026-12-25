# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0b6a1e-3f7c-4b92-8e64-c19a72f0d3b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The part of the Context a question is read with (REQ-2473): the ontology terms its words mean,
each with its definition and the tables and columns that carry it, the golden record table of a
term that is an entity, and the passages of the reference library those terms cite.

The terms are found by the one term search the reference library's glossary walk uses: a term the
question names (``retrieve.named_terms``) and the terms nearest it by embedding
(``reference_library.terms``). Only a term an agent may see (``glossary.agent_view``) that the role
may read, in the domains the question works within, is found, and only the tables and columns the
role is served there are named for it.
"""

# Requirements: REQ-2473

from __future__ import annotations

import logging
import re
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import httpx

from provisa.vector.providers import EmbeddingError

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.glossary import AgentView
    from provisa.gql.label_map import CypherLabelMap
    from provisa.reference_library.library import Embedder
    from provisa.reference_library.terms import Term

log = logging.getLogger(__name__)

#: REQ-2473 (6): the most terms a question is read with, and the most narrower terms of each.
MAX_TERMS = 5
MAX_NARROWER = 5
#: The most of :data:`MAX_TERMS` found by meaning alone.
MAX_BY_MEANING = 3
#: The most library passages given, and the most of each one's text.
MAX_PASSAGES = 3
PASSAGE_CHARS = 1200


@dataclass(frozen=True)
class TermTable:
    """A table carrying a term, and its columns that do, as each query language names them:
    ``names`` and ``columns`` by target. ``whole``: the table itself carries the term."""

    table_id: int
    type_name: str
    names: Mapping[str, str]
    columns: Mapping[str, tuple[str, ...]]
    whole: bool

    def read_by(self, tables: Collection[int], columns: Collection[tuple[int | None, str]]) -> bool:
        """Whether a statement that read ``tables`` and ``columns`` (:class:`answered.Account`)
        read what carries the term here: the table when that does, else one of its columns."""
        if self.table_id not in tables:
            return False
        names = {"*", *(c.casefold() for c in self.columns["sql"])}
        return self.whole or any(t in (self.table_id, None) and c in names for t, c in columns)


@dataclass(frozen=True)
class ReadTerm:
    """A term as the model is given it. ``synonyms`` are the terms meaning the same, ``narrower``
    those that are a kind of it, ``golden`` the golden record tables of the entity it is."""

    id: int
    name: str
    status: str  # approved, or draft: proposed and not yet approved
    definition: str | None
    tables: tuple[TermTable, ...] = ()
    metrics: tuple[str, ...] = ()
    synonyms: tuple[tuple[str, str | None], ...] = ()
    narrower: tuple[ReadTerm, ...] = ()
    golden: tuple[TermTable, ...] = ()

    def read_by(
        self, tables: Collection[int], columns: Collection[tuple[int | None, str]]
    ) -> set[int]:
        """The tables where a statement read what its meaning leads to: its own data, its golden
        records' and its narrower terms'."""
        held = (*self.tables, *self.golden)
        own = {t.table_id for t in held if t.read_by(tables, columns)}
        return own.union(*(n.read_by(tables, columns) for n in self.narrower))


@dataclass(frozen=True)
class CitedPassage:
    """A passage of the reference library a matched term cites: ``path`` is where it sits, from
    its document down."""

    term: str
    path: str
    text: str


@dataclass(frozen=True)
class QuestionContext:
    """What a question is read with. ``by_name_only`` (REQ-2473 (7)): the embedding model did not
    answer, so no term was looked for by meaning, and How this was answered says so."""

    terms: tuple[ReadTerm, ...] = ()
    passages: tuple[CitedPassage, ...] = ()
    by_name_only: bool = False

    def used(
        self, tables: Mapping[int, str], columns: Collection[tuple[int | None, str]], query: str
    ) -> list[dict]:
        """The terms the answer used, for How this was answered: those whose data ``query`` read
        (``tables``: the tables it used, by id, as the answer names them; ``columns``: the columns
        it read of them) or whose metric it names. A term given to the model and left unread is
        not one."""
        out = []
        for term in self.terms:
            data = term.read_by(tables, columns)
            read = [tables[tid] for tid in tables if tid in data]
            if not read and not any(re.search(rf"\b{re.escape(m)}\b", query) for m in term.metrics):
                continue
            narrower = [n.name for n in term.narrower if n.read_by(tables, columns)]
            out.append(
                {
                    "name": term.name,
                    "status": term.status,
                    "definition": term.definition,
                    "same_as": [name for name, _ in term.synonyms],
                    "narrower": narrower,
                    "tables": read,
                }
            )
        return out


#: A question read with no term: the ontology holds none it means.
NO_CONTEXT = QuestionContext()


async def read_context(
    app_state: Any,
    role: str,
    question: str,
    scope: frozenset[str] | None,
    ctx: Any,
    label_map: CypherLabelMap,
    metrics: Collection[str],
) -> QuestionContext:
    """What ``question`` is read with for ``role``, within ``scope`` (REQ-2253; None: no
    selection). ``ctx`` and ``label_map`` are the role's, which name the tables; ``metrics`` the
    names of the metrics the question may use."""
    from provisa.security.selected_domains import narrowed, within

    if getattr(app_state, "model_db", None) is None:
        return NO_CONTEXT  # no org is bound, so there is no ontology (as _resolve_llm_org_ctx)
    started = time.perf_counter()
    # A selection a caller already bound (an MCP tool call's) is narrowed, never widened.
    with within(narrowed(scope)):
        found = await _read(app_state, role, question, ctx, label_map, metrics)
    log.info(
        "NL context: %d terms, %d passages in %d ms",
        len(found.terms),
        len(found.passages),
        round((time.perf_counter() - started) * 1000),
    )
    return found


async def _read(
    app_state: Any,
    role: str,
    question: str,
    ctx: Any,
    label_map: CypherLabelMap,
    metrics: Collection[str],
) -> QuestionContext:
    from provisa.api.mcp.tools import enabled_embedding_model
    from provisa.reference_library.retrieve import org_embedder, role_domains
    from provisa.security.selected_domains import narrowed, wildcard_narrowed

    allowed = wildcard_narrowed(narrowed(role_domains(app_state, role)))
    # REQ-2282: an org with no embedding model still searches, by words alone.
    has_model = await enabled_embedding_model(app_state) is not None
    embedder = await org_embedder(app_state) if has_model else None
    async with app_state.model_db.acquire() as conn:
        ontology = await _ontology(conn, allowed, _Tables(ctx, label_map), metrics)
        if not ontology.usable:
            return NO_CONTEXT
        named = _named(question, ontology.usable)
        near: list[int] = []
        query: list[float] | None = None
        failed = False
        if embedder is not None:
            try:
                query, near = await _by_meaning(conn, question, ontology, named, embedder)
            except (EmbeddingError, httpx.HTTPError) as exc:
                # A question is answered without its embedding (run_nl_job's matcher states the
                # same rule); the answer says terms were matched by name only.
                log.warning("NL context: terms matched by name only: %s", exc)
                failed = True
        matched = ontology.ranked(named, near)
        terms = tuple([await _with_golden(conn, t, ontology) for t in matched])
        cited = await _citations(conn, terms, ontology) if query is not None else {}
    passages: tuple[CitedPassage, ...] = ()
    if cited:
        assert embedder is not None and query is not None
        passages = await _passages(app_state, role, embedder, query, cited)
    return QuestionContext(terms, passages, by_name_only=failed)


# -- names --------------------------------------------------------------------------------------


class _Tables:
    """The tables the role is served in the bound selection, and how each language names them."""

    def __init__(self, ctx: Any, label_map: CypherLabelMap) -> None:
        from provisa.nl.scope import table_metas
        from provisa.security.selected_domains import admits

        self._ctx = ctx
        self._nodes = label_map.nodes
        self._metas = {m.table_id: m for m in table_metas(ctx) if admits(m.domain_id)}

    def carrying(self, bound: Collection[tuple[int, str | None]]) -> tuple[TermTable, ...]:
        """The tables of ``bound`` ((table id, column), column None for the whole table) the role
        is served, each with the bound columns it is served. A table bound only by columns the
        role is not served is left out."""
        columns: dict[int, list[str]] = {}
        whole = {table_id for table_id, column in bound if column is None}
        for table_id, column in bound:
            if table_id not in self._metas:
                continue
            if column is None:
                columns.setdefault(table_id, [])
            elif (table_id, column) in self._ctx.physical_to_sql:
                held = columns.setdefault(table_id, [])
                if column not in held:
                    held.append(column)
        return tuple(self._table(t, held, t in whole) for t, held in columns.items())

    def _table(self, table_id: int, columns: Sequence[str], whole: bool) -> TermTable:
        from provisa.compiler.naming import domain_to_sql_name
        from provisa.compiler.sql_rewrite import semantic_table_name

        meta = self._metas[table_id]
        domain = domain_to_sql_name(meta.domain_id) if meta.domain_id else "default"
        sql = [self._ctx.physical_to_sql[(table_id, c)] for c in columns]
        names = {"sql": f"{domain}.{semantic_table_name(meta)}", "graphql": meta.type_name}
        held = {
            "sql": tuple(sql),
            "graphql": tuple(self._ctx.physical_to_gql[(table_id, c)] for c in columns),
        }
        node = self._nodes.get(meta.type_name)
        if node is not None:
            property_of = {alias: prop for prop, alias in node.properties.items()}
            names["cypher"] = node.label
            held["cypher"] = tuple(property_of[c] for c in sql if c in property_of)
        return TermTable(table_id, meta.type_name, names, held, whole)


# -- the terms ----------------------------------------------------------------------------------


def _reached(start: Sequence[int], onward: Mapping[int, Collection[int]]) -> list[int]:
    """``start``, then every term reached from it over ``onward``, nearest first."""
    found = dict.fromkeys(start)
    queue = list(found)
    for here in queue:  # grows as it is read
        for t in onward.get(here, ()):
            if t not in found:
                found[t] = None
                queue.append(t)
    return queue


@dataclass
class _Ontology:
    """The ontology as the question may draw on it. ``usable`` are the terms that may be matched:
    those an agent may see, the role may read, and that lead to data the role is served."""

    view: AgentView
    in_service: Mapping[int, Term]
    readable: frozenset[int]
    bound: Mapping[int, list[tuple[int, str | None]]]
    measured: Mapping[int, list[str]]
    tables: _Tables
    metrics: Collection[str]
    usable: dict[int, Term] = field(default_factory=dict)
    _synonyms: dict[int, list[int]] = field(default_factory=dict)
    _kinds: dict[int, list[int]] = field(default_factory=dict)
    _rooted: frozenset[int] = frozenset()
    _down: Mapping[int, Collection[int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        from provisa.core.glossary import EQUIVALENCE_EDGE_TYPES, agent_down

        self._rooted = frozenset(self.bound) | frozenset(self.measured)
        # A path ends at the first term holding data, so none goes on from one.
        self._down = {
            t: sorted(d) for t, d in agent_down(self.view).items() if t not in self._rooted
        }
        for a, b, rel_type in self.view.edges:
            if a not in self.readable or b not in self.readable:
                continue
            if rel_type in EQUIVALENCE_EDGE_TYPES:
                self._synonyms.setdefault(a, []).append(b)
                self._synonyms.setdefault(b, []).append(a)
            elif rel_type == "KIND_OF":  # a is a kind of b
                self._kinds.setdefault(b, []).append(a)
        for tid in sorted(self.readable):
            if self.carrying(tid) or self.metrics_of(tid):
                self.usable[tid] = self.in_service[tid]

    def same(self, term_id: int) -> list[int]:
        """``term_id``, then the readable terms meaning the same, over synonym edges either way."""
        return _reached([term_id], self._synonyms)

    def kinds(self, term_id: int) -> list[int]:
        """The readable terms that are a kind of ``term_id``, to any depth, nearest first."""
        same = self.same(term_id)
        return _reached(same, self._kinds)[len(same) :]

    def _ends(self, term_id: int) -> list[int]:
        """The terms holding the data ``term_id`` leads to: itself, else those its paths end at."""
        return [t for t in _reached([term_id], self._down) if t in self._rooted]

    def carrying(self, term_id: int) -> tuple[TermTable, ...]:
        ends = dict.fromkeys(end for t in self.same(term_id) for end in self._ends(t))
        return self.tables.carrying([b for end in ends for b in self.bound.get(end, ())])

    def metrics_of(self, term_id: int) -> tuple[str, ...]:
        return tuple(
            m for t in self.same(term_id) for m in self.measured.get(t, ()) if m in self.metrics
        )

    def term(self, term_id: int) -> ReadTerm:
        held = self.in_service[term_id]
        return ReadTerm(
            id=term_id,
            name=held.name,
            status=self.view.named[term_id],
            definition=held.definition,
            tables=self.carrying(term_id),
            metrics=self.metrics_of(term_id),
        )

    def _approved_first(self, ids: Sequence[int]) -> list[int]:
        return sorted(ids, key=lambda t: self.view.named[t] != "approved")

    def ranked(self, named: Sequence[int], near: Sequence[int]) -> list[ReadTerm]:
        """The best matches, at most :data:`MAX_TERMS`: those the question names before those near
        it in meaning, an approved term before a proposed one in each (REQ-2473 (2)). A term
        already given as another's synonym or narrower term is not given again."""
        out: list[ReadTerm] = []
        given: set[int] = set()
        ordered = [*self._approved_first(named), *self._approved_first(near)]
        for tid in ordered:
            if tid in given or len(out) == MAX_TERMS:
                continue
            kinds = [k for k in self.kinds(tid) if k in self.usable]
            kinds = self._approved_first(kinds)[:MAX_NARROWER]
            same = self.same(tid)
            given.update(same, kinds)
            synonyms = [self.in_service[t] for t in same[1:]]
            out.append(
                replace(
                    self.term(tid),
                    synonyms=tuple((s.name, s.definition) for s in synonyms),
                    narrower=tuple(self.term(k) for k in kinds),
                )
            )
        return out


async def _ontology(
    conn: Connection,
    allowed: frozenset[str] | None,
    tables: _Tables,
    metrics: Collection[str],
) -> _Ontology:
    from provisa.core.glossary import readable_term, term_excluded_from_ontology
    from provisa.core.ontology_exclusion import technical_domains
    from provisa.core.repositories import glossary
    from provisa.reference_library import terms

    view = await glossary.agent_visible(conn)
    domains = await glossary.term_domains(conn)
    technical = await technical_domains(conn)
    bound: dict[int, list[tuple[int, str | None]]] = {}
    for b in await glossary.named_bindings(conn):
        # A command's output column grounds a term too, and is no table's.
        if b["table_id"] is not None:
            bound.setdefault(b["term_id"], []).append((b["table_id"], b["column_name"]))
    return _Ontology(
        view=view,
        in_service=await terms.in_service(conn),
        readable=frozenset(
            tid
            for tid in view.named
            if readable_term(allowed, domains.get(tid, set()))
            and not term_excluded_from_ontology(domains.get(tid, set()), technical)
        ),
        bound=bound,
        measured=await glossary.metric_groundings_of(conn),
        tables=tables,
        metrics=metrics,
    )


def _named(question: str, usable: Mapping[int, Term]) -> list[int]:
    """The terms the question names, in its order: as written, then with each word's abbreviation
    written out and its plural made singular (REQ-2473 (1))."""
    from provisa.core.glossary import normalize_term
    from provisa.core.inflection import singular
    from provisa.reference_library.retrieve import named_terms

    spelled = " ".join(singular(normalize_term(word)) for word in question.split())
    return list(dict.fromkeys([*named_terms(question, usable), *named_terms(spelled, usable)]))


async def _by_meaning(
    conn: Connection,
    question: str,
    ontology: _Ontology,
    named: Sequence[int],
    embedder: Embedder,
) -> tuple[list[float], list[int]]:
    """The question's embedding, and the terms nearest it that it does not name. The index is
    brought up to date first, as the library's walk does."""
    from provisa.reference_library import terms

    await terms.refresh(conn, ontology.in_service, embedder)
    query = list((await embedder.embed([question]))[0])
    given = {t for n in named for t in (*ontology.same(n), *ontology.kinds(n))}
    others = [t for t in ontology.usable if t not in given]
    return query, [t for t, _ in await terms.nearest_terms(conn, query, others, MAX_BY_MEANING)]


async def _with_golden(conn: Connection, term: ReadTerm, ontology: _Ontology) -> ReadTerm:
    """``term`` with the golden record tables of the entity it, or a term meaning the same, is."""
    from sqlalchemy import select

    from provisa.core.schema_org import entities, registered_tables

    names = {
        r.name
        for r in (
            await conn.execute_core(
                select(entities.c.name).where(
                    entities.c.term_id.in_(ontology.same(term.id)), entities.c.retired.is_(False)
                )
            )
        ).fetchall()
    }
    if not names:
        return term
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.golden_record).where(
                registered_tables.c.golden_record.is_not(None),
                registered_tables.c.retired.is_(False),
                registered_tables.c.withdrawn.is_(False),
            )
        )
    ).fetchall()
    golden = ontology.tables.carrying(
        [(r.id, None) for r in rows if r.golden_record["entity"] in names]
    )
    ids = {t.table_id for t in golden}
    return replace(
        term, golden=golden, tables=tuple(t for t in term.tables if t.table_id not in ids)
    )


# -- the passages the terms cite ----------------------------------------------------------------


async def _citations(
    conn: Connection, terms: Sequence[ReadTerm], ontology: _Ontology
) -> dict[str, tuple[str, str]]:
    """The library sections the matched terms cite, by section key, each with the term citing it
    and its document's title: what a scan found and a steward accepted, and what a steward picked,
    where the document still holds it."""
    from provisa.reference_library import store
    from provisa.reference_library import terms as library_terms
    from provisa.reference_library.retrieve import section_key

    citing = {t: term.name for term in terms for t in ontology.same(term.id)}
    documents = {
        c.document_id
        for t in citing
        for c in await library_terms.term_citations(conn, t)
        if c.document_id is not None and c.status == library_terms.ACCEPTED
    }
    if not documents:
        return {}
    kept = await store.documents(conn, ids=sorted(documents), status=store.KEPT, ready=True)
    sections = await store.passage_sections(conn, [d.id for d in kept])
    out: dict[str, tuple[str, str]] = {}
    for document in kept:
        for c in await library_terms.cited_by(conn, document.id):
            if c.term_id in citing and c.state == library_terms.CURRENT:
                key = section_key(*sections[(document.id, c.ordinal)])
                out.setdefault(key, (citing[c.term_id], document.title))
    return out


async def _passages(
    app_state: Any,
    role: str,
    embedder: Embedder,
    query: Sequence[float],
    cited: Mapping[str, tuple[str, str]],
) -> tuple[CitedPassage, ...]:
    """The :data:`MAX_PASSAGES` sections of ``cited`` nearest the question, read as ``role``: one
    its rights or row rules hide is not given."""
    from provisa.reference_library.retrieve import caller_library
    from provisa.reference_library.store import path_in_document
    from provisa.vector.text_search import cosine

    library = await caller_library(app_state, role, embedder.model)
    held = await library.vectors()
    ranked = sorted((k for k in cited if k in held), key=lambda k: (-cosine(query, held[k]), k))
    if not ranked:
        return ()
    sections = await library.sections(ranked)
    out = []
    for key in [k for k in ranked if k in sections][:MAX_PASSAGES]:
        term, title = cited[key]
        body = sections[key].body
        text = body if len(body) <= PASSAGE_CHARS else f"{body[:PASSAGE_CHARS]}..."
        out.append(CitedPassage(term, path_in_document(title, sections[key].heading_path), text))
    return tuple(out)
