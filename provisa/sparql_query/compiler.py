# Copyright (c) 2026 Kenneth Stott
# Canary: 94695c83-88ca-47d3-baae-cc30f0b6fc22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SPARQL front end (REQ-2135): a SELECT, ASK or CONSTRUCT, parsed by rdflib into its SPARQL
algebra and lowered to the graph IR the Cypher front end lowers to, read against the role's
:class:`Vocabulary`. Nothing below the IR is SPARQL's own, and SPARQL is never translated through
Cypher text.

How a query's parts become the IR:

- A group (a basic graph pattern with its FILTERs, BINDs and OPTIONALs) becomes one MATCH. UNION
  gives several groups, each a UNION ALL part of one statement.
- Every variable in a subject position, or the object of an edge or a path, is a NODE, and is a
  node of one label in each INTERPRETATION of the group: the labels its triples allow (a class it
  is typed by, the labels of a property read from it -- every class whose column binds it, for a
  Property term's (REQ-2163) -- an edge's ends) are intersected, and each
  combination of one label per node that every triple holds in is one interpretation, a UNION ALL
  part. The parts are bounded by graph.union_limit.
- An OPTIONAL holding a UNION of one pattern written per edge predicate, each binding ?r to its own
  (the text "Open as SPARQL" writes a relationship of several types as), is one OPTIONAL whose edge
  is of any of them, where they are rows of one junction: the statement is read once, not once per
  type (:func:`_several_type_links`).
- A property triple binds its object variable to the property, or compares it; an edge triple is a
  relationship; a property path is a path expression under REACH; ``?s ?p ?o`` is each of the
  subject label's predicates in turn, a UNION ALL part each, read as that predicate named is, so
  governed as it is (:meth:`_Lowering.predicate_reads`). In a part ?p is an IRI and ?o the value
  or node of that predicate, so a FILTER, BIND or ORDER BY reads them typed, and a value of the
  wrong kind is SPARQL's error, not the engine's. An OPTIONAL over one is a part per predicate
  and one where none matched. An aggregate reads the parts' rows as one.
- A subject of a table with a registered key is one row, so each part reads that row, with no join
  of a table to itself. A subject of a table with none can be several rows: past the lone triple
  each row answers for itself, its other triples are read through a join of its rows on the
  column that names it, which the join guard refuses (V002) by the table's name.
- An open subject is of the classes the role can name a subject of: a table whose key it is not
  served is left out, and so is an edge into one. A query naming one and asking for its subject is
  refused by the table's name.
- The answer: SELECT returns each projected variable as an RDF term (provisa.gql.terms), ASK one
  row when there is a solution, CONSTRUCT the template's triples.

A subject named by its IRI is parsed back to its table and keys (provisa.gql.iri) and matched on
the keys. A SERVICE clause naming a command (provisa.sparql_query.service) is a composed call of it
(ProcedureCall), each column of its rows bound to the variable of the column's name. What the front end does not lower is refused by name.
"""

# Requirements: REQ-1387, REQ-2135, REQ-2163, REQ-2402

from __future__ import annotations

import copy
import collections
import dataclasses
import inspect
import itertools
import re
from collections.abc import Iterator
from urllib.parse import unquote
from dataclasses import dataclass, field
from typing import Any

from pyparsing import MatchFirst, ParseElementEnhance, ParseExpression, ParserElement, Suppress
from rdflib import BNode, Literal as RdfLiteral, URIRef, Variable as RdfVariable
from rdflib.paths import AlternativePath, InvPath, MulPath, NegatedPath, Path, SequencePath
from rdflib.plugins.sparql.algebra import translateQuery
from rdflib.plugins.sparql import parser as _rdf_parser
from rdflib.plugins.sparql.parser import parseQuery
from rdflib.plugins.sparql.parserutils import Comp, CompValue, Param

from provisa.gql.expr_ast import (
    AxiomObject,
    Binary,
    Case,
    CypherExpr,
    FunctionCall,
    IriConst,
    IsNull,
    LabelPredicate,
    ListLiteral,
    Literal,
    Property,
    SubqueryExpr,
    Term,
    TermIri,
    TypedLiteral,
    Unary,
    Variable,
    walk,
)
from provisa.gql.ir import (
    AltPath,
    CypherAST,
    EdgeStep,
    MatchClause,
    MatchStep,
    NegatedEdges,
    NodePattern,
    OrderItem,
    PathExpr,
    PathMode,
    PathPattern,
    Predicate,
    ProcedureCall,
    RelPattern,
    RepeatPath,
    ReturnClause,
    ReturnItem,
    SeqPath,
    TripleTemplate,
    UnwindClause,
    WhereClause,
    WithClause,
)
from provisa.compiler.sql_types import LeftOut
from provisa.gql.iri import parse_subject_iri
from provisa.gql.label_map import GRAPH_ID, is_session_node
from provisa.gql.path_expr import _junction_key
from provisa.gql.terms import subject_key, union_allowance, union_refusal
from provisa.gql.translator_types import CypherTranslateError
from provisa.security import universal_regex
from provisa.security.masking import UNIVERSAL_REGEX_REPLACE
from provisa.security.rights import ONTOLOGY_DOMAIN_ID
from provisa.sparql_query.service import (
    ARGUMENT_PREFIXES,
    CommandCall,
    Commands,
    put_calls,
)
from provisa.sparql_query.vocabulary import (
    DCTERMS,
    OWL,
    RDF,
    RDF_TYPE,
    RDFS,
    SKOS,
    XSD,
    ColumnPredicate,
    Vocabulary,
    edge_iri,
    under_base,
)
from provisa.transpiler import digests

_ORDER_PREFIX = "__ord"
_ORDER_LANES = ("k", "n", "t")  # the kind, number and text an ORDER BY over several kinds sorts by
_KEY_ORDER_PREFIX = "__k"  # ...and a part's, where it sorts an aggregate's groups by their key
_TEMPLATE_PREFIX = "__t"  # a CONSTRUCT's solutions: a variable its template names
_GROUP_PREFIX = "__g"  # an aggregate over a variable predicate: a part's key
_INPUT_PREFIX = "__a"  # ...and an aggregate's input

# REQ-2163: the ontology schema as RDFS/OWL/SKOS, read from ontology._axioms. A triple is an axiom
# when its predicate is one of these, or it is rdf:type with an OWL class; its object is a term
# (TERM), an IRI or term (EITHER), a string (LITERAL) or a boolean (BOOLEAN).
_TERM, _EITHER, _LITERAL, _BOOLEAN = "term", "either", "literal", "boolean"
_AXIOM_OBJECTS = {
    f"{RDFS}subClassOf": _TERM,
    f"{RDFS}subPropertyOf": _TERM,
    # A Class term, or a table class a term-bound column is of: one row per member of the
    # property's domain, so ?p rdfs:domain ?c lists its classes (REQ-2163, amended 2026-12-07:
    # the RDF export states them as one owl:unionOf domain, provisa.sparql_query.rdf_export).
    f"{RDFS}domain": _EITHER,
    f"{RDFS}range": _EITHER,
    f"{SKOS}prefLabel": _LITERAL,
    f"{SKOS}definition": _LITERAL,
    # REQ-1385: a term's equivalence to the IRI an import gave it.
    f"{OWL}equivalentClass": _EITHER,
    f"{OWL}equivalentProperty": _EITHER,
    f"{SKOS}exactMatch": _EITHER,
    # REQ-1387: a retired term's ending, and the successor a person named.
    f"{OWL}deprecated": _BOOLEAN,
    f"{DCTERMS}isReplacedBy": _TERM,
}
_OWL_CLASSES = frozenset({f"{OWL}Class", f"{OWL}ObjectProperty", f"{OWL}DatatypeProperty"})


_KIND_OF = frozenset({f"{RDFS}subClassOf", f"{RDFS}subPropertyOf"})


def _either(a: CypherExpr, b: CypherExpr) -> CypherExpr:
    """``a`` or ``b``, as one value that no AND beside it can split (an OR is no atom of a list of
    conditions, which are ANDed unparenthesized)."""
    return Case(
        None,
        [(a, Literal(True, "boolean")), (b, Literal(True, "boolean"))],
        Literal(False, "boolean"),
    )


def _any_of(value: CypherExpr, ids: list[int]) -> CypherExpr:
    """``value`` is one of ``ids``."""
    out: CypherExpr = Binary("=", value, Literal(ids[0], "number"))
    for i in ids[1:]:
        out = Binary("OR", out, Binary("=", value, Literal(i, "number")))
    return out


def _closure_path(p: Any) -> tuple[str, bool] | None:
    """``p`` as a read of ontology._closure -- rdfs:subClassOf or rdfs:subPropertyOf, zero or more
    (``*``) or one or more (``+``) times -- as (its predicate, one or more); None for any other."""
    if (
        isinstance(p, MulPath)
        and isinstance(p.path, URIRef)
        and str(p.path) in _KIND_OF
        and p.mod in ("*", "+")
    ):
        return str(p.path), p.mod == "+"
    return None


def _is_axiom(p: Any, o: Any) -> bool:
    if isinstance(p, Path):
        return _closure_path(p) is not None
    if _is_var(p):
        return False
    iri = str(p)
    return iri in _AXIOM_OBJECTS or (
        iri == RDF_TYPE and isinstance(o, URIRef) and str(o) in _OWL_CLASSES
    )


def _names_a_term(value: CypherExpr) -> bool:
    """A variable bound to ``value`` names a glossary term, which the ontology's axioms are about:
    an axiom's subject or object, or one an OPTIONAL binds where it matched."""
    if isinstance(value, Case):
        return bool(value.whens) and all(_names_a_term(v) for _, v in value.whens)
    return isinstance(value, (TermIri, AxiomObject))


RDF_NIL = URIRef(f"{RDF}nil")

# The functions the back end lowers by the name given here, each of the arguments named.
_SHARED_SCALARS = {
    "Builtin_STRLEN": "char_length",
    "Builtin_CEIL": "ceil",
    "Builtin_FLOOR": "floor",
    "Builtin_STRBEFORE": "strbefore",
    "Builtin_STRAFTER": "strafter",
    "Builtin_YEAR": "year",
    "Builtin_MONTH": "month",
    "Builtin_DAY": "day",
    "Builtin_HOURS": "hours",
    "Builtin_MINUTES": "minutes",
    "Builtin_SECONDS": "seconds",
    "Builtin_NOW": "now",
}
_SHARED_SCALAR_ARGS = {
    "Builtin_STRBEFORE": ("arg1", "arg2"),
    "Builtin_STRAFTER": ("arg1", "arg2"),
    "Builtin_NOW": (),
}
# The hash functions (SPARQL 1.1 17.4.6), by the algorithm the back end's one call names.
_HASHES = {
    "Builtin_MD5": "md5",
    "Builtin_SHA1": "sha1",
    "Builtin_SHA256": "sha256",
    "Builtin_SHA384": "sha384",
    "Builtin_SHA512": "sha512",
}
_XSD_CAST_FNS = {
    f"{XSD}integer": "toInteger",
    f"{XSD}double": "toFloat",
    f"{XSD}float": "toFloat",
    f"{XSD}string": "toString",
    f"{XSD}boolean": "toBoolean",
    f"{XSD}decimal": "toDecimal",
    f"{XSD}date": "toDate",
    f"{XSD}dateTime": "toDateTime",
}


class SparqlRefused(CypherTranslateError):
    """A SPARQL query the front end does not lower; the message names what."""


def model_graph_refusal(what: str, base: str) -> SparqlRefused:
    """A graph IRI under the model's base IRI names the model's own graph (REQ-2135, amended
    2026-11-23): refused by name."""
    return SparqlRefused(
        f"{what} names the model's own graph, under its base IRI <{base}>: write its rows without "
        "a graph, and keep session objects in a graph outside the base"
    )


@dataclass
class CompiledSparql:
    """The IR of one SPARQL query. ``form`` is SELECT, ASK or CONSTRUCT; ``variables`` are a
    SELECT's projected variables, in order (its answer's other columns are not part of it).
    ``empty`` is a query no interpretation can match: it is answered with no solution, unrun."""

    form: str
    ast: CypherAST | None
    variables: list[str]
    empty: bool = False
    #: The one solution an empty query still has: an aggregate over no solutions (COUNT is 0).
    empty_row: dict[str, Any] | None = None
    #: REQ-2426: the relationships the query names that were left out for its reader (server-side
    #: only; their hidden tables are never told the reader).
    left_out: tuple[LeftOut, ...] = ()
    #: The statement it was admitted as, with its graph variables, once it was
    #: (sparql_router.semantic_statement, REQ-2403); a kept query is admitted once.
    admitted: tuple[Any, dict[str, Any]] | None = field(default=None, compare=False, repr=False)


# --- groups ------------------------------------------------------------------------------------


@dataclass
class _Group:
    """A basic graph pattern with what applies to it."""

    triples: list[tuple[Any, Any, Any]] = field(default_factory=list)
    filters: list[Any] = field(default_factory=list)
    binds: list[tuple[str, Any]] = field(default_factory=list)
    optionals: list["_Group"] = field(default_factory=list)
    #: OPTIONALs with a variable predicate that did not match: this group holds where none of
    #: their predicates does.
    absent: list["_Group"] = field(default_factory=list)
    #: FILTER EXISTS patterns: this group holds where each of them does.
    present: list["_Group"] = field(default_factory=list)
    #: The terms a GRAPH pattern reads in a named graph: (term, the graph's IRI). Every other
    #: node is the default graph's (REQ-2135, amended 2026-11-23).
    graph_nodes: list[tuple[Any, str]] = field(default_factory=list)
    #: A GRAPH pattern's own variable for a variable it reads -> that variable (_in_graph), until
    #: _resolve_graphs settles them.
    aliases: dict[str, str] = field(default_factory=dict)
    #: A GRAPH pattern's own variable for an IRI it reads -> the IRI: the node it names there.
    pins: dict[str, str] = field(default_factory=dict)
    #: Pairs of node variables that are one term read in two graphs, joined by their IRI.
    same: list[tuple[str, str]] = field(default_factory=list)
    #: The commands its SERVICE clauses call (REQ-2402): each column binds its variable.
    calls: list[CommandCall] = field(default_factory=list)
    #: An EXISTS, NOT EXISTS or MINUS pattern: a condition the asker wrote, so what it needs of a
    #: masked column is refused as any other condition on it is (REQ-531).
    asked: bool = False
    #: Of an EXISTS, NOT EXISTS or MINUS pattern: the variables of it only an OPTIONAL of the
    #: group it tests binds. Where one is unbound it is the pattern's own (SPARQL 1.1, 18.6).
    unbound_free: tuple[str, ...] = ()
    #: Of a MINUS pattern: the variables the group it is taken from shares with it. A solution
    #: leaving each of them unbound shares none, and is never removed (SPARQL 1.1, 18.5).
    shared: frozenset[str] | None = None

    def columns(self) -> set[str]:
        """The variables its commands' columns bind."""
        return {name for call in self.calls for name, _ in call.columns}

    def joined(self, other: "_Group") -> "_Group":
        return _Group(
            [*self.triples, *other.triples],
            [*self.filters, *other.filters],
            [*self.binds, *other.binds],
            [*self.optionals, *other.optionals],
            [*self.absent, *other.absent],
            [*self.present, *other.present],
            [*self.graph_nodes, *other.graph_nodes],
            {**self.aliases, **other.aliases},
            {**self.pins, **other.pins},
            [*self.same, *other.same],
            [*self.calls, *other.calls],
        )


_GRAPH_VARS = itertools.count()


def _in_graph(group: _Group, graph: str, scoped: dict[Any, RdfVariable] | None = None) -> None:
    """Read the node terms of ``group`` (its subjects, and each object no literal and no class)
    in the named ``graph``, its OPTIONALs and EXISTS patterns too: each is a variable of the
    graph's own, standing for its term (``aliases``, ``pins``), since a term is a node of its own
    in each graph that holds it (an IRI's session node is the graph's, a blank node is never
    shared). A term a GRAPH pattern inside it read in its own graph stays there. ``scoped`` is
    each term's variable in this graph, one for the term across the pattern."""
    scoped = {} if scoped is None else scoped
    inner = {term for term, _ in group.graph_nodes}

    def put(term: Any) -> Any:
        if isinstance(term, RdfLiteral) or term in inner:
            return term
        if term not in scoped:
            scoped[term] = RdfVariable(f"__g{next(_GRAPH_VARS)}")
        fresh = scoped[term]
        if fresh not in held:
            held.add(fresh)
            group.graph_nodes.append((fresh, graph))
        if _is_var(term):
            group.aliases[str(fresh)] = str(term)
        elif isinstance(term, URIRef):
            group.pins[str(fresh)] = str(term)
        return fresh

    held = set(inner)
    triples = []
    for s, p, o in group.triples:
        if _is_axiom(p, o):
            triples.append((s, p, o))  # read from ontology._axioms: no node of any graph
            continue
        node_object = not (isinstance(p, URIRef) and str(p) == RDF_TYPE)
        triples.append((put(s), p, put(o) if node_object else o))
    group.triples = triples
    for nested in (*group.optionals, *group.absent, *group.present):
        _in_graph(nested, graph, scoped)


def _renamed(group: _Group, old: str, new: str) -> None:
    """``group`` (its OPTIONALs and EXISTS patterns too) with the variable ``old`` named
    ``new``."""
    was, now = RdfVariable(old), RdfVariable(new)

    def put(term: Any) -> Any:
        return now if term == was else term

    group.triples = [(put(s), put(p), put(o)) for s, p, o in group.triples]
    group.graph_nodes = [(put(t), g) for t, g in group.graph_nodes]
    group.filters = [_expr_renamed(f, was, now) for f in group.filters]
    group.binds = [(new if v == old else v, _expr_renamed(e, was, now)) for v, e in group.binds]
    group.aliases.pop(old, None)
    group.aliases = {f: new if v == old else v for f, v in group.aliases.items()}
    if old in group.pins:
        group.pins[new] = group.pins.pop(old)
    group.same = [(new if a == old else a, new if b == old else b) for a, b in group.same]
    group.unbound_free = tuple(new if v == old else v for v in group.unbound_free)
    if group.shared is not None:
        group.shared = frozenset(new if v == old else v for v in group.shared)
    for nested in (*group.optionals, *group.absent, *group.present):
        _renamed(nested, old, new)


def _expr_renamed(e: Any, was: RdfVariable, now: RdfVariable) -> Any:
    """The expression ``e`` with the variable ``was`` named ``now``, wherever in it (an EXISTS's
    pattern too, which rdflib keeps on the expression's attributes); ``e`` itself unchanged."""
    if isinstance(e, RdfVariable):
        return now if e == was else e
    if isinstance(e, CompValue):
        out = type(e).__new__(type(e))
        out.__dict__.update({k: _expr_renamed(v, was, now) for k, v in e.__dict__.items()})
        for k, v in e.items():
            out[k] = _expr_renamed(v, was, now)
        return out
    if isinstance(e, (list, tuple, set)):
        return type(e)(_expr_renamed(x, was, now) for x in e)
    return e


def _copied(group: _Group) -> _Group:
    """``group`` and the patterns in it as new groups, to be renamed apart from ``group``."""
    return dataclasses.replace(
        group,
        triples=list(group.triples),
        filters=list(group.filters),
        binds=list(group.binds),
        optionals=[_copied(o) for o in group.optionals],
        absent=[_copied(a) for a in group.absent],
        present=[_copied(w) for w in group.present],
        graph_nodes=list(group.graph_nodes),
        aliases=dict(group.aliases),
        pins=dict(group.pins),
        same=list(group.same),
        calls=list(group.calls),
    )


#: The variables the compiler names (_opened_objects, _in_graph, _numbered, _localized): each is
#: one pattern's own already.
_COMPILER_VAR = re.compile(r"_object\d+|__g\d+|__gv\d+|__local\d+")


def _all_vars(group: _Group) -> set[str]:
    """Every variable ``group`` names, in its patterns, FILTERs and BINDs and those inside it."""
    out = {str(t) for triple in group.triples for t in triple if _is_var(t)}
    out |= {v for f in group.filters for v in _expr_vars(f)}
    out |= {v for var, e in group.binds for v in {var, *_expr_vars(e)}}
    out |= set(group.aliases.values())
    for nested in (*group.optionals, *group.absent, *group.present):
        out |= _all_vars(nested)
    return out


def _scope_vars(group: _Group) -> set[str]:
    """The variables a solution of ``group`` may bind: its patterns', a GRAPH pattern's (by the
    variable it stands for), its BINDs', its VALUES rows' and its OPTIONALs'."""
    out = _bound_vars(group) | set(group.aliases.values())
    for o in group.optionals:
        out |= _scope_vars(o)
    return out


def _localized(inner: _Group, scope: set[str], names: Iterator[int]) -> _Group:
    """The pattern ``inner`` of an EXISTS, a NOT EXISTS, a MINUS, with each variable outside
    ``scope`` (the variables of the solution it is read against) named its own: SPARQL 1.1
    (18.6) reads such a variable as unbound there, so a pattern joined to the group later never
    binds it."""
    out = _copied(inner)
    for var in sorted(_all_vars(inner) - scope):
        if not _COMPILER_VAR.fullmatch(var):
            _renamed(out, var, f"__local{next(names)}")
    return out


_FRESH_GRAPH_VAR = re.compile(r"__g\d+")


def _numbered(group: _Group) -> _Group:
    """``group`` with the variables GRAPH patterns gave it named by their order in it, so one
    query compiles to one statement whatever was compiled before it."""
    order: list[str] = []

    def collect(g: _Group) -> None:
        for triple in g.triples:
            for t in triple:
                name = str(t)
                if _is_var(t) and _FRESH_GRAPH_VAR.fullmatch(name) and name not in order:
                    order.append(name)
        for nested in (*g.optionals, *g.absent, *g.present):
            collect(nested)

    collect(group)
    for i, name in enumerate(order):
        _renamed(group, name, f"__gv{i}")
    return group


def _resolve_graphs(group: _Group, outer: frozenset[str] = frozenset()) -> _Group:
    """Settle the variables GRAPH patterns gave the terms they read (_in_graph): a variable read
    in one place (one graph, or the default graph) keeps its name; one read in several is a node
    in each, the copies joined by their IRI (``same``; SPARQL 18.6, a variable is one term
    across the patterns that read it). ``outer`` holds the enclosing group's variables."""
    copies: dict[str, list[str]] = {}
    for fresh, var in group.aliases.items():
        copies.setdefault(var, []).append(fresh)
    own = {str(t) for triple in group.triples for t in triple if _is_var(t)}
    for var, fresh in copies.items():
        if var not in own and var not in outer:
            _renamed(group, fresh[0], var)
            fresh = fresh[1:]
        group.same.extend((var, f) for f in fresh)
    group.aliases = {}
    held = outer | {str(t) for triple in group.triples for t in triple if _is_var(t)}
    group.optionals = [_resolve_graphs(o, held) for o in group.optionals]
    group.absent = [_resolve_graphs(a, held) for a in group.absent]
    group.present = [_resolve_graphs(w, held) for w in group.present]
    return group


def _conjuncts(e: Any) -> list[Any]:
    """A FILTER's conditions: rdflib joins a group's FILTERs into one conjunction."""
    if getattr(e, "name", None) == "ConditionalAndExpression":
        return [*_conjuncts(e.expr), *(c for other in e.other or [] for c in _conjuncts(other))]
    return [e]


def _one_pattern(p: CompValue, what: str, names: Iterator[int], outer: frozenset[str]) -> _Group:
    groups = _alternatives(p, names, outer)
    if len(groups) != 1:
        raise SparqlRefused(f"A {what} holding a UNION is not supported")
    _no_calls(groups[0], what)
    groups[0].asked = True
    return groups[0]


def _no_calls(group: _Group, what: str) -> None:
    """A command runs before the statement reading its rows, so it is called for the query, never
    for each solution an OPTIONAL, MINUS or EXISTS is read for."""
    if group.calls:
        raise SparqlRefused(
            f"SERVICE {group.calls[0].iri} in a {what} is not supported; call it beside the pattern"
        )


def _joins_by_required(group: _Group, alternatives: list[_Group]) -> None:
    """An OPTIONAL holding a UNION is read as ``group`` joined with each alternative: exact while
    each joins ``group`` by what its required patterns bind. A variable only an earlier OPTIONAL
    binds is unbound where that one matched nothing, and so joins any; a BIND to a variable
    ``group`` binds already is no extension of it."""
    held = _scope_vars(group)
    optional_only = held - _certain_vars(group)
    for alternative in alternatives:
        if (_pattern_vars(alternative) | set(alternative.aliases.values())) & optional_only:
            raise SparqlRefused(
                "An OPTIONAL holding a UNION that joins by a variable only an earlier OPTIONAL "
                "binds is not supported"
            )
        if {var for var, _ in alternative.binds} & held:
            raise SparqlRefused(
                "An OPTIONAL holding a UNION that BINDs a variable the pattern before it binds is "
                "not supported"
            )


def _link_place(group: _Group, link: _Group) -> int:
    """Where among ``group``'s OPTIONALs ``link``, one read as a link of several types, goes:
    first, so its match is looked for once for each solution of the pattern, not again for each
    row the OPTIONALs written before it make of that solution (a term with a hundred column
    references had its links matched a hundred times). The rows are the same: it joins by what the
    pattern's required part binds (:func:`_joins_by_required`). Last, as written, where its FILTERs
    read a variable one of the others binds."""
    read = {v for f in link.filters for v in _expr_vars(f)}
    read |= {v for t in (*link.present, *link.absent) for v in _all_vars(t)}
    return len(group.optionals) if read & (_scope_vars(group) - _certain_vars(group)) else 0


def _unbound(alternative: _Group) -> _Group:
    """An OPTIONAL's alternative as the pattern a solution it did not extend has no match of: its
    BINDs bind nothing a NOT EXISTS keeps, so they are dropped, unless its FILTERs (an EXISTS or
    NOT EXISTS too) or its triples read them."""
    bound = {var for var, _ in alternative.binds}
    if any(bound & _expr_vars(f) for f in alternative.filters) or any(
        bound & _all_vars(t) for t in (*alternative.present, *alternative.absent)
    ):
        raise SparqlRefused(
            "An OPTIONAL holding a UNION whose FILTER reads a variable a BIND of it binds is "
            "not supported"
        )
    if bound & _pattern_vars(alternative):
        raise SparqlRefused(
            "An OPTIONAL holding a UNION whose pattern reads a variable a BIND of it binds is "
            "not supported"
        )
    return dataclasses.replace(alternative, binds=[], asked=True)


def _pattern_vars(group: _Group) -> set[str]:
    return {str(t) for triple in group.triples for t in triple if _is_var(t)} | group.columns()


def _given_vars(group: _Group) -> set[str]:
    """The variables ``group``'s BINDs and VALUES rows bind, and those a GRAPH pattern's own
    variables stand for."""
    return {var for var, _ in group.binds} | set(group.aliases.values())


def _opened_objects(group: _Group, names: Iterator[int]) -> _Group:
    """``group`` with the constant object of each variable predicate read as a fresh variable
    equal to it, so ``?s ?p "x"`` is each predicate in turn, as ``?s ?p ?o`` is. ``names``
    numbers it across the query: a pattern and the EXISTS inside it each have their own."""
    triples = []
    for s, p, o in group.triples:
        if _is_var(p) and not _is_var(o) and not isinstance(o, BNode):
            fresh = RdfVariable(f"_object{next(names)}")
            group.filters.append(
                CompValue("RelationalExpression", expr=fresh, op="=", other=o, _vars={fresh})
            )
            o = fresh
        triples.append((s, p, o))
    group.triples = triples
    return group


def _values_rows(p: CompValue) -> list[dict[Any, Any]] | None:
    """The rows of a VALUES block, each without its UNDEFs; None for anything else."""
    if p.name != "ToMultiSet" or getattr(p.p, "name", None) != "values":
        return None
    return [{k: v for k, v in row.items() if v != "UNDEF"} for row in p.p.res]


def _substituted(group: _Group, row: dict[Any, Any]) -> _Group:
    def put(term: Any) -> Any:
        return row.get(term, term)

    # A GRAPH pattern's variable for a variable the row binds to an IRI names that IRI there.
    given = {str(k): v for k, v in row.items() if isinstance(v, URIRef)}
    pins = {**group.pins, **{f: str(given[v]) for f, v in group.aliases.items() if v in given}}
    aliases = {f: v for f, v in group.aliases.items() if v not in given}
    return dataclasses.replace(
        group,
        triples=[(put(s), put(p), put(o)) for s, p, o in group.triples],
        filters=list(group.filters),  # each row opens its own objects (_opened_objects)
        graph_nodes=[(put(t), g) for t, g in group.graph_nodes],
        optionals=[_substituted(o, row) for o in group.optionals],
        absent=[_substituted(a, row) for a in group.absent],
        # An EXISTS pattern's variables outside the group were named its own (_localized), so
        # what the row gives is the group's: SPARQL 1.1 (18.6) puts it in the pattern.
        present=[_substituted(w, row) for w in group.present],
        aliases=aliases,
        pins=pins,
    )


def _with_row(group: _Group, row: dict[Any, Any], names: Iterator[int]) -> _Group | None:
    """``group`` holding one VALUES row: each variable the row binds is its term in the triples,
    so the term constrains them as a constant does, and bound to it for the rest of the query.
    None when the row puts a literal where a subject stands: that row has no solution."""
    placed = _substituted(group, row)
    if any(isinstance(s, RdfLiteral) for s, _, _ in placed.triples):
        return None
    placed.binds = [*((str(k), v) for k, v in row.items()), *placed.binds]
    return _reopened(placed, names)


def _reopened(group: _Group, names: Iterator[int]) -> _Group:
    """``group`` and the patterns in it each with its constant objects of variable predicates
    opened (_opened_objects), as a term put in place of a variable leaves them."""
    _opened_objects(group, names)
    for nested in (*group.optionals, *group.absent, *group.present):
        _reopened(nested, names)
    return group


def _constants(group: _Group) -> dict[Any, Any]:
    """The terms ``group``'s VALUES rows and BINDs of a constant give its variables."""
    return {
        RdfVariable(var): term
        for var, term in group.binds
        if isinstance(term, (URIRef, RdfLiteral))
    }


def _tested_against(
    group: _Group,
    condition: Any,
    scope: set[str],
    certain: set[str],
    given: dict[Any, Any],
    names: Iterator[int],
    outer: frozenset[str],
) -> bool:
    """Put the FILTER EXISTS or FILTER NOT EXISTS ``condition`` on ``group``, read against the
    solutions binding ``scope``, each binding ``certain`` and holding the terms ``given``: SPARQL
    1.1 (18.6) puts each term the solution binds in its pattern, and reads every other variable of
    the pattern as its own.
    False where the group then has no solution."""
    kind = condition.name.removeprefix("Builtin_")
    inner = _one_pattern(condition.graph, kind, names, outer | scope)
    inner = _substituted(_localized(inner, scope | outer, names), given)
    if any(isinstance(s, RdfLiteral) for s, _, _ in inner.triples):
        return kind != "EXISTS"  # a literal is no subject: the pattern never matches
    if _of_its_own_triples(inner, group):
        return kind == "EXISTS"  # each solution of the group matches it: nothing to read
    inner.unbound_free = tuple(sorted(_all_vars(inner) & (scope - certain)))
    (group.present if kind == "EXISTS" else group.absent).append(_reopened(inner, names))
    return True


def _of_its_own_triples(inner: _Group, group: _Group) -> bool:
    """Whether the EXISTS pattern ``inner`` is nothing but triple patterns ``group`` itself
    requires, term for term: each solution of the group is a match of it (SPARQL 1.1, 18.6), so
    ``?s ?p ?o FILTER EXISTS { ?s ?p ?o }`` keeps every solution and NOT EXISTS none, with nothing
    read again."""
    bare = _Group(triples=list(inner.triples), asked=inner.asked)
    return (
        bool(inner.triples)
        and dataclasses.replace(inner, unbound_free=()) == bare
        and all(t in group.triples for t in inner.triples)
    )


def _certain_vars(group: _Group) -> set[str]:
    """The variables each solution of ``group`` binds: its own patterns' and BINDs', not its
    OPTIONALs'."""
    return _pattern_vars(group) | _given_vars(group)


_EXISTS_KINDS = ("Builtin_EXISTS", "Builtin_NOTEXISTS")


def _extending(
    optional: _Group,
    group: _Group,
    conditions: list[Any],
    names: Iterator[int],
    outer: frozenset[str],
) -> _Group | None:
    """The OPTIONAL's pattern ``optional`` (one alternative of a UNION in it) as it extends each
    solution of ``group``: a term the group gives a variable is the OPTIONAL's too, and its FILTER,
    ``conditions``, is read over both (SPARQL 1.1, 18.5 LeftJoin). None where it never matches."""
    given = _constants(group)
    opt = _reopened(_substituted(optional, given), names) if given else optional
    if any(isinstance(s, RdfLiteral) for s, _, _ in opt.triples):
        return None  # a literal is no subject
    if not conditions:
        return opt
    opt = dataclasses.replace(
        opt, filters=list(opt.filters), present=list(opt.present), absent=list(opt.absent)
    )
    scope = _scope_vars(group) | _scope_vars(opt)
    certain = _certain_vars(group) | _certain_vars(opt)
    given = {**_constants(opt), **given}
    for condition in conditions:
        if getattr(condition, "name", None) not in _EXISTS_KINDS:
            opt.filters.append(condition)
        elif not _tested_against(opt, condition, scope, certain, given, names, outer):
            opt.filters.append(RdfLiteral(False))  # its EXISTS never holds
    return opt


def _alternatives(
    p: CompValue, names: Iterator[int], outer: frozenset[str] = frozenset()
) -> list[_Group]:
    """``p`` as the groups whose solutions together are its own (a UNION's sides apart). ``names``
    numbers the query's fresh variables (_opened_objects). ``outer`` holds the variables of the
    solutions an enclosing EXISTS pattern is read against: SPARQL 1.1 (18.6) puts their terms in
    the whole of that pattern, so they are bound in each EXISTS and MINUS inside it too."""
    name = p.name
    if name == "BGP":
        return [_opened_objects(_Group(triples=list(p.triples)), names)]
    if name == "Join":
        for table, rest in ((p.p2, p.p1), (p.p1, p.p2)):
            rows = _values_rows(table)
            if rows is not None:
                return [
                    group
                    for a in _alternatives(rest, names, outer)
                    for row in rows
                    if (group := _with_row(a, row, names)) is not None
                ]
        return [
            a.joined(b)
            for a in _alternatives(p.p1, names, outer)
            for b in _alternatives(p.p2, names, outer)
        ]
    if name == "Union":
        return [*_alternatives(p.p1, names, outer), *_alternatives(p.p2, names, outer)]
    if name == "Filter":
        groups = _alternatives(p.p, names, outer)
        held = []
        for g in groups:
            scope, certain = _scope_vars(g), _certain_vars(g)
            holds = True
            for condition in _conjuncts(p.expr):
                if getattr(condition, "name", None) in _EXISTS_KINDS:
                    given = _constants(g)
                    tested = _tested_against(g, condition, scope, certain, given, names, outer)
                    holds = tested and holds
                else:
                    g.filters.append(condition)
            if holds:
                held.append(g)
        return held
    if name == "Minus":
        # SPARQL 18.5: a solution sharing no variable with the right side is never removed. The
        # right side is read on its own: a variable of it the left side does not bind is its own.
        groups = _alternatives(p.p1, names, outer)
        inner = _one_pattern(p.p2, "MINUS", names, outer)
        for g in groups:
            scope = _scope_vars(g)
            shared = scope & _pattern_vars(inner)
            if not shared:
                continue
            if scope & {v for o in inner.optionals for v in _scope_vars(o)}:
                raise SparqlRefused(
                    "A MINUS whose OPTIONAL binds a variable of the pattern it is taken from is "
                    "not supported"
                )
            placed = _substituted(_localized(inner, scope | outer, names), _constants(g))
            placed.shared = frozenset(shared)
            placed.unbound_free = tuple(sorted(shared - _certain_vars(g)))
            g.absent.append(_reopened(placed, names))
        return groups
    if name == "Extend":
        groups = _alternatives(p.p, names, outer)
        for g in groups:
            g.binds.append((str(p.var), p.expr))
        return groups
    if name == "LeftJoin":
        optional = _alternatives(p.p2, names, outer)
        for o in optional:
            _no_calls(o, "OPTIONAL")
        conditions = (
            _conjuncts(p.expr)
            if p.expr is not None and getattr(p.expr, "name", None) != "TrueFilter"
            else []
        )
        extended, alone = [], []
        for g in _alternatives(p.p1, names, outer):
            placed = [
                opt
                for o in optional
                if (opt := _extending(o, g, conditions, names, outer)) is not None
            ]
            if len(placed) > 1:
                # An OPTIONAL holding a UNION (SPARQL 18.5, LeftJoin): each solution extended by
                # each alternative it joins, and alone where it joins none of them.
                _joins_by_required(g, placed)
                extended.extend(_copied(g).joined(_copied(opt)) for opt in placed)
                scope = _scope_vars(g) | outer
                g.absent.extend(_localized(_unbound(opt), scope, names) for opt in placed)
            elif any(isinstance(p, _LinkOf) for opt in placed for _, p, _ in opt.triples):
                _joins_by_required(g, placed)  # as the UNION it was written as is
                at = _link_place(g, placed[0])
                g.optionals[at:at] = placed
            else:
                g.optionals.extend(placed)
            alone.append(g)
        return [*extended, *alone]
    if name == "Graph":
        # REQ-2135 (amended 2026-11-23): a GRAPH pattern reads a session graph's objects alone.
        if not isinstance(p.term, URIRef):
            raise SparqlRefused("A GRAPH pattern names its graph by a variable; name it by its IRI")
        groups = _alternatives(p.p, names, outer)
        for g in groups:
            _in_graph(g, str(p.term))
        return groups
    if name == "CommandCall":
        return [_Group(calls=[p.call])]
    rows = _values_rows(p)
    if rows is not None:
        return [_Group(binds=[(str(k), v) for k, v in row.items()]) for row in rows]
    if name in ("ToMultiSet", "values"):
        raise SparqlRefused("Sub-SELECTs are not supported")
    if name in ("Group", "AggregateJoin"):
        raise SparqlRefused("GROUP BY and aggregates are supported only at the top of a query")
    raise SparqlRefused(f"The SPARQL operator {name} is not supported")


@dataclass
class _Deferred:
    """A group's BINDs and FILTERs read after its OPTIONALs are lowered."""

    binds: list[tuple[str, Any]] = field(default_factory=list)
    filters: list[Any] = field(default_factory=list)


def _free_vars(expr: Any) -> set[str]:
    """The variables an expression reads."""
    if isinstance(expr, RdfVariable):
        return {str(expr)}
    if isinstance(expr, CompValue):
        return {str(v) for v in expr["_vars"]}
    return set()


def _expr_vars(e: Any) -> set[str]:
    """The variables an expression names, wherever in it."""
    if isinstance(e, RdfVariable):
        return {str(e)}
    if isinstance(e, (list, tuple)):
        return {v for x in e for v in _expr_vars(x)}
    if isinstance(e, CompValue):
        return {v for x in e.values() for v in _expr_vars(x)}
    return set()


def _bound_vars(group: "_Group") -> set[str]:
    """The variables ``group`` and the OPTIONALs in it bind."""
    out = {str(t) for triple in group.triples for t in triple if _is_var(t)} | group.columns()
    out |= {var for var, _ in group.binds}
    for o in group.optionals:
        out |= _bound_vars(o)
    return out


def _reads_a_variable_predicate(group: "_Group") -> bool:
    """Whether ``group``, or an OPTIONAL in it, has a variable predicate."""
    return any(_is_var(p) for _, p, _ in group.triples) or any(
        _reads_a_variable_predicate(o) for o in group.optionals
    )


def _opened_vars(group: "_Group") -> set[str]:
    """The predicates and objects of ``group``'s variable predicates: each is of another kind in
    each part."""
    out = {str(t) for _, p, o in group.triples if _is_var(p) for t in (p, o) if _is_var(t)}
    for o in group.optionals:
        out |= _opened_vars(o)
    return out


@dataclass
class _PartOrder:
    """What one ORDER BY condition sorts in one UNION ALL part: what it is there, its value, and
    the kind, number and text it sorts by where the parts' values are of several kinds."""

    side: tuple[str, Any] | None
    value: CypherExpr
    lanes: list[CypherExpr]


#: A pattern that matches every row, with nothing to read (_presences).
_ALWAYS = Literal(True, "boolean")


class _NoSolution(Exception):
    """This part of the query has no solution: it is left out of the union."""


def _holds_somewhere(condition: CypherExpr) -> None:
    """Raises where a group's condition is settled false (or an error) for its part."""
    if isinstance(condition, Literal) and condition.value in (False, None):
        raise _NoSolution


def _bind_iri(var: str, iri: str, bindings: dict[str, tuple[CypherExpr, str | None]]) -> None:
    """``var`` is the IRI ``iri``: bound to it, or already that IRI."""
    bound = bindings.get(var)
    if bound is None:
        bindings[var] = (IriConst(iri), None)
    elif not (isinstance(bound[0], IriConst) and bound[0].iri == iri):
        raise _NoSolution


def _ends_of(reads: list[tuple[int, str, Predicate, str | None]]) -> dict[str, str] | None:
    """The label each read's object takes, or None where the reads disagree on what it is: one
    edge's target and another's, or a node and a value."""
    ends: dict[str, str] = {}
    values: set[str] = set()
    for _, obj, _, target in reads:
        if target is None:
            values.add(obj)
        elif ends.setdefault(obj, target) != target:
            return None
    return None if values & set(ends) else ends


def _exists_body(matches: list[MatchClause], where: CypherExpr | None) -> CypherAST:
    """The statement of an EXISTS over ``matches``, each of them required."""
    return CypherAST(
        pipeline=[
            MatchStep(
                [dataclasses.replace(m, optional=False) for m in matches],
                WhereClause(where) if where is not None else None,
            )
        ],
        return_clause=ReturnClause([ReturnItem(Literal(1, "number"), "one", name="one")]),
        order_by=[],
        skip=None,
        limit=None,
    )


@dataclass
class _Aggregation:
    """A query's GROUP BY: its keys (variables; empty for one group of every solution), its
    aggregates by the variable each result is, the projection's rebindings over them (in the
    order they apply) and its HAVING conditions."""

    keys: list[str]
    aggregates: dict[str, Any]
    rebinds: list[tuple[str, Any]]
    having: list[Any]

    def key_names(self) -> dict[str, str]:
        """Every name of a key, with the key it is: its own, the SAMPLE of it the algebra reads it
        by beside an aggregate, and a projection's ``(?key AS ?name)``."""
        names = {key: key for key in self.keys}
        for res, a in self.aggregates.items():
            if a.name == "Aggregate_Sample" and str(a.vars) in self.keys:
                names[res] = str(a.vars)
        for var, expr in self.rebinds:
            if isinstance(expr, RdfVariable) and str(expr) in names:
                names[var] = names[str(expr)]
        return names


def _aggregation(p: CompValue) -> tuple[CompValue, _Aggregation | None]:
    """Peel a GROUP BY's rebindings and HAVING off ``p``: the pattern it groups, and it."""
    rebinds: list[tuple[str, Any]] = []
    having: list[Any] = []
    top = p
    while p.name in ("Extend", "Filter"):
        if p.name == "Extend":
            rebinds.append((str(p.var), p.expr))
        else:
            having.append(p.expr)
        p = p.p
    if p.name != "AggregateJoin":
        return top, None
    group = p.p
    # GROUP BY an expression with no AS: rdflib binds it by an Extend with no variable under the
    # Group and gives its key as None. Each is named and grouped by; nothing can project it, so
    # which None names which expression does not matter.
    unnamed: list[CompValue] = []
    below = group.p
    while below.name == "Extend" and below.var is None:
        unnamed.append(below)
        below = below.p
    unnamed.reverse()
    keys = []
    for key in group.expr or []:
        if key is None:
            extend = unnamed.pop(0)
            extend["var"] = RdfVariable(f"__group{len(keys)}__")
            key = extend.var
        if not isinstance(key, RdfVariable):
            raise SparqlRefused("GROUP BY groups by variables; bind an expression to one first")
        keys.append(str(key))
    grouped = group.p
    aggregates = {str(a.res): a for a in p.A}
    return grouped, _Aggregation(keys, aggregates, list(reversed(rebinds)), having)


_AGGREGATE_NAMES = {
    "Aggregate_Count": "count",
    "Aggregate_Sum": "sum",
    "Aggregate_Avg": "avg",
    "Aggregate_Min": "min",
    "Aggregate_Max": "max",
    "Aggregate_Sample": "min",
    "Aggregate_GroupConcat": "group_concat",
}
_NUMERIC = {f"{XSD}{t}" for t in ("integer", "decimal", "double", "float")}

# What one side of a comparison is, and the kinds a variable predicate's object takes part by part.
_IRI, _NODE, _VALUE, _NUMBER, _TEXT = "iri", "node", "value", "number", "text"
_DATES = frozenset({f"{XSD}date", f"{XSD}dateTime"})
#: The kinds an operator or function takes, of what it is given.
_WANTS = {
    **dict.fromkeys(
        (
            "Builtin_CONTAINS",
            "Builtin_STRSTARTS",
            "Builtin_STRENDS",
            "Builtin_STRLEN",
            "Builtin_LCASE",
            "Builtin_UCASE",
            "Builtin_STRBEFORE",
            "Builtin_STRAFTER",
            "Builtin_SUBSTR",
            "Builtin_REPLACE",
            "Builtin_REGEX",
            "Builtin_CONCAT",
            "Builtin_ENCODE_FOR_URI",
            *_HASHES,
        ),
        frozenset({_TEXT}),
    ),
    **dict.fromkeys(
        (
            "AdditiveExpression",
            "MultiplicativeExpression",
            "UnaryMinus",
            "UnaryPlus",
            "Builtin_ABS",
            "Builtin_CEIL",
            "Builtin_FLOOR",
            "Builtin_ROUND",
        ),
        frozenset({_NUMBER}),
    ),
    **dict.fromkeys(
        (
            "Builtin_YEAR",
            "Builtin_MONTH",
            "Builtin_DAY",
            "Builtin_HOURS",
            "Builtin_MINUTES",
            "Builtin_SECONDS",
        ),
        _DATES,
    ),
}


def _kind_of(datatype: str | None) -> str | None:
    """A column or literal's kind: a number, text, or its datatype; None where it has none."""
    if datatype in _NUMERIC:
        return _NUMBER
    return _TEXT if datatype == f"{XSD}string" else datatype


def _solution_modifiers(p: CompValue) -> tuple[CompValue, dict[str, Any]]:
    """Peel Slice, Distinct, Project and OrderBy off ``p``: the pattern under them, and them."""
    mods: dict[str, Any] = {}
    while p.name in ("Slice", "Distinct", "Reduced", "Project", "OrderBy"):
        if p.name == "Slice":
            mods["offset"] = p.start or None
            mods["limit"] = p.length
        elif p.name == "Distinct":
            mods["distinct"] = True
        elif p.name == "Project":
            mods["project"] = [str(v) for v in p.PV]
        elif p.name == "OrderBy":
            mods["order"] = list(p.expr)
        p = p.p
    return p, mods


# --- paths -------------------------------------------------------------------------------------


def _keep_negated_inverse_iris() -> None:
    """rdflib's grammar (7.6) parses a negated set's inverse member, the ``^b`` of ``!(a|^b)``, as
    an InversePath that keeps no IRI: its rule names no Param, so the IRI is dropped. Give the rule
    the Param it lacks, so the member reaches the algebra as ``InversePath(part=b)``."""
    one_of = _rdf_parser.PathOneInPropertySet
    assert isinstance(one_of, MatchFirst)  # iri | A | '^' (iri | A)
    inverse = next(e for e in one_of.exprs if isinstance(e, Comp) and e.name == "InversePath")
    inverse.expr = Suppress("^") + Param("part", _rdf_parser.iri | _rdf_parser.A)


_keep_negated_inverse_iris()


def _settle_arity(action: Any) -> None:
    """Tell pyparsing how many of (text, location, tokens) a parse action takes. It finds out by
    trying, on the action's first call, with a count every thread shares: two first parses at once
    count past the end, and that rule then refuses every query until the process restarts."""
    held = dict(zip(action.__code__.co_freevars, action.__closure__, strict=True))
    if "found_arity" not in held:
        return  # a builtin of one argument, which pyparsing calls as such from the start
    given = inspect.signature(held["func"].cell_contents).parameters.values()
    takes = 3 if any(p.kind is p.VAR_POSITIONAL for p in given) else min(len(given), 3)
    held["limit"].cell_contents = 3 - takes
    held["found_arity"].cell_contents = True


def _parse_outside_packrat_cache() -> None:
    """Parse SPARQL outside pyparsing's packrat cache. The cache is one per process, sized for the
    Cypher expression grammar's nested literals (provisa.cypher.expr_parser, 16 384 entries), and
    every parse through it holds its process-wide lock. rdflib's grammar gains nothing from it:
    through it, the 41-51 KB SPARQL a term's graph opens as took 21-28 s to parse on a CI runner
    (run 52165587512), about six times its uncached time, half the request's 60 s timeout. Each
    element of the grammar, the rule replaced above included, parses uncached.

    Without that lock parses run side by side, so what pyparsing would change in the grammar on a
    first parse is done here: its rules are merged (``streamline``) and its actions' arity set."""
    _rdf_parser.QueryUnit.streamline()
    _rdf_parser.UpdateUnit.streamline()
    seen: set[int] = set()
    stack: list[ParserElement] = [_rdf_parser.QueryUnit, _rdf_parser.UpdateUnit]
    while stack:
        element = stack.pop()
        if id(element) in seen:
            continue
        seen.add(id(element))
        setattr(element, "_parse", element._parseNoCache)
        for action in element.parseAction:
            _settle_arity(action)
        stack.extend(element.ignoreExprs)
        if isinstance(element, ParseExpression):
            stack.extend(element.exprs)
        elif isinstance(element, ParseElementEnhance) and element.expr is not None:
            stack.append(element.expr)


_parse_outside_packrat_cache()


def _negated_member(arg: Any) -> tuple[Any, bool]:
    """A negated set's member: its IRI, and whether it is an inverse edge."""
    if isinstance(arg, InvPath):
        return arg.arg, True
    if isinstance(arg, CompValue) and arg.name == "InversePath":
        return arg.part, True
    return arg, False


class _LinkOf(AlternativePath):
    """An edge of any of several predicates, each a type of one junction, that is one relationship
    variable, ``name``: its type is what a :class:`_LinkIri` binds."""

    def __init__(self, name: str, *iris: URIRef) -> None:
        super().__init__(*iris)
        self.name = name


@dataclass(frozen=True)
class _LinkIri:
    """The predicate of the edge a :class:`_LinkOf` matched, as a BIND's expression: the IRI of the
    type the relationship variable ``name`` is of, by type."""

    name: str
    iris: tuple[tuple[str, str], ...]

    def bound(self) -> Case:
        kind = FunctionCall("type", [Variable(self.name)])
        return Case(
            None,
            [(Binary("=", kind, Literal(t, "string")), IriConst(iri)) for t, iri in self.iris],
            None,
        )


def _nested(e: Any) -> Iterator[Any]:
    """Each value directly in the algebra node or list ``e``, an EXISTS's pattern (which rdflib
    keeps on the expression's attributes) too; not the variables a node lists as in its scope."""
    if isinstance(e, CompValue):
        for key, value in (*e.items(), *e.__dict__.items()):
            if key not in ("_vars", "PV"):
                yield value
    elif isinstance(e, (list, tuple, set, frozenset)):
        yield from e


def _mentions(e: Any, var: RdfVariable) -> int:
    """How often the algebra ``e`` names ``var``, its answer's columns apart."""
    if isinstance(e, RdfVariable):
        return int(e == var)
    return sum(_mentions(x, var) for x in _nested(e))


def _union_sides(p: Any) -> list[Any]:
    if isinstance(p, CompValue) and p.name == "Union":
        return [*_union_sides(p.p1), *_union_sides(p.p2)]
    return [p]


def _one_edge_apart(
    sides: list[Any], vocab: Vocabulary
) -> tuple[Any, list[Any], list[URIRef]] | None:
    """The UNION's ``sides`` as one pattern written once per edge predicate, each binding one
    variable to its own (``?a rel:X ?b . BIND(rel:X AS ?r)``): that variable, the pattern's other
    triples with the edge's first (its predicate the first side's), and the predicates in turn.
    None where they are anything else."""
    var: Any = None
    shared: tuple | None = None
    first: list[Any] = []
    iris: list[URIRef] = []
    for side in sides:
        if not (
            isinstance(side, CompValue)
            and side.name == "Extend"
            and isinstance(side.expr, URIRef)
            and side.p.name == "BGP"
        ):
            return None
        edges = [t for t in side.p.triples if t[1] == side.expr]
        if len(edges) != 1 or side.expr in iris or str(side.expr) not in vocab.edges:
            return None
        rest = [t for t in side.p.triples if t is not edges[0]]
        shape = (edges[0][0], edges[0][2], collections.Counter(map(repr, rest)))
        if shared is None:
            var, shared, first = side.var, shape, [edges[0], *rest]
        elif side.var != var or shape != shared:
            return None
        iris.append(side.expr)
    return var, first, iris


def _of_one_junction(
    iris: list[URIRef], vocab: Vocabulary, lm: Any
) -> list[tuple[str, str]] | None:
    """The type of each edge predicate of ``iris``, with it, where they are types of one junction
    between the same two labels, which one hop reads together (``[r:A|B]``); None where not."""
    types: list[tuple[str, str]] = []
    junctions = set()
    for iri in iris:
        edges = vocab.edges[str(iri)]
        held = lm.aliases.get(edges[0].rel_type) or [
            m for m in (lm.relationships.get(edges[0].rel_type),) if m is not None
        ]
        if len(edges) != 1 or len(held) != 1:
            return None
        junctions.add(_junction_key(held[0]))
        types.append((edges[0].rel_type, str(iri)))
    return types if len(junctions) == 1 and None not in junctions else None


def _several_type_links(
    e: Any, whole: Any, lowering: "_Lowering", lm: Any, names: Iterator[int]
) -> None:
    """In the algebra ``e`` of the query ``whole``, each OPTIONAL holding a UNION of one pattern
    per edge predicate, each binding ?r to its own, made one pattern whose edge is of any of them.
    Read as a UNION, the pattern before the OPTIONAL is joined with each side, and read once more
    where none matched: the query's every walk and OPTIONAL, times its number of types and one.

    Exact where one hop reads the types together (:func:`_of_one_junction`); an end of the edge is
    the OPTIONAL's own, so what matched is told by a row of it; each of its nodes is of one class;
    and nothing but the answer reads ?r, whose value is then a choice of IRIs. Any other UNION is
    read as it was."""
    for inner in _nested(e):
        _several_type_links(inner, whole, lowering, lm, names)
    if not (isinstance(e, CompValue) and e.name == "LeftJoin"):
        return
    # The OPTIONAL's own triples (what its FILTER reads) are joined with the UNION.
    joined = [e.p2.p1, e.p2.p2] if e.p2.name == "Join" else [e.p2]
    unions = [p for p in joined if p.name == "Union"]
    others = [p for p in joined if p.name != "Union"]
    if len(unions) != 1 or any(p.name != "BGP" for p in others):
        return
    vocab = lowering.vocab
    sides = _union_sides(unions[0])
    found = _one_edge_apart(sides, vocab)
    if found is None:
        return
    var, triples, iris = found
    types = _of_one_junction(iris, vocab, lm)
    if types is None or _mentions(whole, var) != len(sides):
        return
    (source, _, target), rest = triples[0], triples[1:]
    ends = [t for t in (source, target) if _is_var(t)]
    if len(ends) != 2 or source == target or all(_mentions(e.p1, t) for t in ends):
        return
    rest += [t for p in others for t in p.triples]
    if any(_is_var(p) or _is_axiom(p, o) for _, p, o in rest):
        return
    if len(lowering.interpretations(_Group([triples[0], *rest]), {})) != 1:
        return
    name = f"__link{next(names)}"
    link = (source, _LinkOf(name, *iris), target)
    held = CompValue("BGP", triples=[link, *rest])
    e["p2"] = CompValue("Extend", p=held, expr=_LinkIri(name, tuple(types)), var=var)


def _path_expr(path: Any, vocab: Vocabulary) -> PathExpr:
    if isinstance(path, URIRef):
        # REQ-2163 (amended 2026-12-09): an object property's term is the edge of every
        # relationship its key columns join on, any one of them a step.
        steps = tuple(EdgeStep(t) for t in _edge_types(str(path), vocab))
        return steps[0] if len(steps) == 1 else AltPath(steps)
    if isinstance(path, InvPath):
        return _inverse(_path_expr(path.arg, vocab))
    if isinstance(path, SequencePath):
        return SeqPath(tuple(_path_expr(a, vocab) for a in path.args))
    if isinstance(path, AlternativePath):
        return AltPath(tuple(_path_expr(a, vocab) for a in path.args))
    if isinstance(path, MulPath):
        lo, hi = {"*": (0, None), "+": (1, None), "?": (0, 1)}[path.mod]
        return RepeatPath(_path_expr(path.path, vocab), lo, hi)
    if isinstance(path, NegatedPath):
        members = [_negated_member(a) for a in path.args]
        sets = []
        for inverse in (False, True):
            iris = [str(iri) for iri, inv in members if inv == inverse]
            if iris:
                names = tuple(
                    t for iri in iris if iri in vocab.edges for t in _edge_types(iri, vocab)
                )
                sets.append(NegatedEdges(names, inverse=inverse))
        # !(a|^b) is either: an edge forward that is not a, or one backward that is not b.
        return sets[0] if len(sets) == 1 else AltPath(tuple(sets))
    raise SparqlRefused(f"The property path {path} is not supported")


def _edge_types(iri: str, vocab: Vocabulary) -> list[str]:
    """The relationship types the edge predicate ``iri`` reads: one for a relationship's own,
    one per relationship for an object property's term (REQ-2163, amended 2026-12-09)."""
    edges = vocab.edges.get(iri)
    if not edges:
        raise SparqlRefused(f"<{iri}> is no edge predicate, and a property path walks edges")
    return list(dict.fromkeys(ep.rel_type for ep in edges))


def _inverse(path: PathExpr) -> PathExpr:
    if isinstance(path, EdgeStep):
        return EdgeStep(path.rel_type, not path.inverse)
    if isinstance(path, NegatedEdges):
        return NegatedEdges(path.rel_types, not path.inverse)
    if isinstance(path, SeqPath):
        return SeqPath(tuple(_inverse(p) for p in reversed(path.parts)))
    if isinstance(path, AltPath):
        return AltPath(tuple(_inverse(p) for p in path.options))
    return RepeatPath(_inverse(path.body), path.min, path.max)


def _ends(path: PathExpr, vocab: Vocabulary, lm: Any) -> tuple[set[str], set[str]]:
    """The labels a path can start and end at."""
    if isinstance(path, EdgeStep | NegatedEdges):
        every = [ep for eps in vocab.edges.values() for ep in eps]
        if isinstance(path, EdgeStep):
            eps = [ep for ep in every if ep.rel_type == path.rel_type]
        else:
            # REQ-2376: every type but some is a wildcard -- each edge's ends within the domains
            # the domain filter selects (path_expr reads the same relationships).
            eps = [
                ep
                for ep in every
                if ep.rel_type not in path.rel_types
                and lm.wildcard_reaches(ep.source)
                and lm.wildcard_reaches(ep.target)
            ]
        starts, ends = {ep.source for ep in eps}, {ep.target for ep in eps}
        return (ends, starts) if path.inverse else (starts, ends)
    if isinstance(path, SeqPath):
        return _ends(path.parts[0], vocab, lm)[0], _ends(path.parts[-1], vocab, lm)[1]
    if isinstance(path, AltPath):
        pairs = [_ends(o, vocab, lm) for o in path.options]
        return set().union(*(a for a, _ in pairs)), set().union(*(b for _, b in pairs))
    starts, ends = _ends(path.body, vocab, lm)
    if path.min == 0:
        return starts | ends, starts | ends
    return starts, ends


# --- the compiler ------------------------------------------------------------------------------


def _is_var(t: Any) -> bool:
    return isinstance(t, RdfVariable)


class _Lowering:
    """One SPARQL query's lowering against ``vocab``."""

    def __init__(self, vocab: Vocabulary, lm: Any, limit: int, allowed: int) -> None:
        self.vocab = vocab
        self._lm = lm
        self.limit = limit  # graph.union_limit
        self.allowed = allowed  # the branches this query may have
        self._placed: set[str] = set()
        self._axioms = 0  # REQ-2163: the ontology._axioms nodes placed so far
        self._rows = 0  # the subject-row joins placed in this statement
        self._opened: set[str] = set()  # this part's variable predicates and their objects
        self._items = 0  # the UNWINDs of a property of many values placed so far
        self._frees = 0  # the variables an EXISTS reads as its own where unbound (_unbound_cases)
        #: Each node variable of the statement read in a named graph -> the graph's IRI.
        self._graph_of: dict[str, str] = {}
        #: REQ-2402: each column of a command -> the command's IRI. A row may leave one unbound (a
        #: null), which joins any value.
        self._columns: dict[str, str] = {}

    # -- node labels ----------------------------------------------------------------------

    def _subject_node(self, term: Any, named: dict[str, str], keys: dict[str, tuple]) -> str:
        """The node variable a subject or object position names; an IRI gets its own."""
        if _is_var(term):
            return str(term)
        if isinstance(term, BNode):
            return named.setdefault(str(term), f"_b{len(named)}")
        if isinstance(term, URIRef):
            # Named by its place among the group's constants, so both passes over the group
            # (its interpretations, then its MATCH) name it alike.
            iri = str(term)
            if iri not in named:
                named[iri] = f"_n{len(named)}"
                keys[named[iri]] = (iri,)
            return named[iri]
        raise SparqlRefused(f"A literal {term} can't be a subject")

    def interpretations(self, group: _Group, outer: dict[str, str]) -> list[dict[str, str]]:
        """Every assignment of one label to each node variable of ``group`` its triples allow.
        ``outer`` holds the labels of variables already assigned (an OPTIONAL's enclosing group)."""
        admissible, named = self._admissible(group, outer)
        names = list(admissible)
        found = []
        for combo in itertools.product(*admissible.values()):
            assignment = dict(zip(names, combo))
            if self._holds(group, assignment, named):
                found.append(assignment)
        return found

    def _graphs_of(
        self, group: _Group, named: dict[str, str], keys: dict[str, tuple]
    ) -> dict[str, str]:
        """Each node variable a GRAPH pattern reads -> its graph's IRI. A graph under the base
        IRI (the model's own) is refused by name."""
        out: dict[str, str] = {}
        for term, graph in group.graph_nodes:
            if under_base(graph, self.vocab.base):
                raise model_graph_refusal(f"GRAPH <{graph}>", self.vocab.base)
            if isinstance(term, RdfLiteral):
                continue
            out[self._subject_node(term, named, keys)] = graph
        return out

    def _session_iri(self, iri: str) -> bool:
        """Whether ``iri`` names a session object (an IRI outside the base, in a session)."""
        return self.vocab.session is not None and not under_base(iri, self.vocab.base)

    def _admissible(
        self, group: _Group, outer: dict[str, str]
    ) -> tuple[dict[str, list[str]], dict[str, str]]:
        """Each node variable of ``group`` -> the labels its triples allow, and the node variable
        each constant names."""
        allowed: dict[str, set[str] | None] = {}
        named: dict[str, str] = {}
        keys: dict[str, tuple] = {v: (iri,) for v, iri in group.pins.items()}

        def allow(var: str, labels: set[str] | None) -> None:
            current = allowed.get(var)
            if labels is None:
                allowed.setdefault(var, None)
                return
            allowed[var] = labels if current is None else current & labels

        constraints: list[tuple[str, str, str]] = []  # (kind, s, o/iri)
        for s, p, o in group.triples:
            if _is_axiom(p, o):
                continue  # read from ontology._axioms: its terms are no nodes of the graph
            sv = self._subject_node(s, named, keys)
            if isinstance(p, Path):
                path = _path_expr(p, self.vocab)
                starts, ends = _ends(path, self.vocab, self._lm)
                allow(sv, starts)
                allow(self._subject_node(o, named, keys), ends)
                continue
            if _is_var(p):
                allow(sv, None)
                continue
            iri = str(p)
            if iri == RDF_TYPE:
                if _is_var(o):
                    allow(sv, None)
                else:
                    allow(sv, set(self.vocab.labels_of_class(str(o))))
                continue
            if iri in self.vocab.columns:
                allow(sv, {cp.label for cp in self.vocab.columns[iri]})
                continue
            if iri in self.vocab.edges:
                ov = self._subject_node(o, named, keys)
                allow(sv, {ep.source for ep in self.vocab.edges[iri]})
                allow(ov, {ep.target for ep in self.vocab.edges[iri]})
                constraints.append(("edge", sv, iri))
                constraints.append(("edge-target", ov, iri))
                continue
            allow(sv, set())  # a predicate the vocabulary does not have: no solution
        session = self.vocab.session
        for var, iri_tuple in keys.items():
            if self._session_iri(iri_tuple[0]):
                assert session is not None
                allow(var, set(session.labels))  # an IRI outside the base: a session node
                continue
            ref = parse_subject_iri(self.vocab.base, iri_tuple[0])
            labels = {
                label
                for label in self.vocab.classes_of
                if ref is not None and self._is_table(label, ref.domain, ref.table)
            }
            allow(var, labels)
        graphs = self._graphs_of(group, named, keys)
        # A subject nothing constrains names no class, so it is no request for one whose subjects
        # the role cannot name. REQ-2376: nor is it a reference to any -- an unbound predicate or
        # class is a wildcard, reaching only the domains the domain filter selects.
        everything = {
            label
            for label in self.vocab.classes_of
            if self._node(label).key_readable and self._lm.wildcard_reaches(label)
        }
        # REQ-2135 (amended 2026-11-23): a node of a named graph is a session node of it; a node
        # of the default graph is a model row or a session node of no named graph.
        session_labels = session.labels if session is not None else frozenset()
        tags = set(session.tags.values()) if session is not None else set()
        in_default = (everything | session_labels) - tags
        admissible: dict[str, list[str]] = {}
        for var, labels in allowed.items():
            if var in outer:
                labels = {outer[var]} if labels is None or outer[var] in labels else set()
            held = everything if labels is None else labels
            if session is not None:
                held = (held if labels is not None else held | session_labels) & (
                    session_labels if var in graphs else in_default
                )
            elif var in graphs:
                held = set()  # no session: no named graph holds anything
            admissible[var] = sorted(held)
        return admissible, named

    def _is_table(self, label: str, domain: str, table: str) -> bool:
        nm = self._node(label)
        session = self.vocab.session
        # A model label the session overlays is read from a session relation of its own name;
        # its subjects are its model table's.
        overlaid = session is not None and label in session.model_tables
        name = session.model_tables[label] if overlaid else nm.table_name  # type: ignore[union-attr]
        return nm.domain_id == domain and name == table

    def _node(self, label: str) -> Any:
        return self._lm.nodes[label]

    def _holds(self, group: _Group, labels: dict[str, str], named: dict[str, str]) -> bool:
        """Whether every edge triple of ``group`` joins its two labels as assigned."""
        for s, p, o in group.triples:
            if isinstance(p, Path) or _is_var(p) or str(p) not in self.vocab.edges:
                continue
            sv = str(s) if _is_var(s) else named.get(str(s), "")
            ov = str(o) if _is_var(o) else named.get(str(o), "")
            if not any(
                ep.source == labels.get(sv) and ep.target == labels.get(ov)
                for ep in self.vocab.edges[str(p)]
            ):
                return False
        return True

    # -- one group, one interpretation ----------------------------------------------------

    def lower_group(
        self,
        group: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
        optional: bool,
        deferred: "_Deferred | None" = None,
        reads: dict[int, Predicate] | None = None,
        through_rows: bool = False,
        unwinds: list[UnwindClause] | None = None,
    ) -> MatchStep:
        """The MATCH of ``group`` with its nodes labelled ``labels``. ``bindings`` gains each
        variable the group binds to a value: (its expression, its datatype). ``reads`` is the
        predicate each variable predicate stands for in this part, by its triple's place in the
        group (:meth:`predicate_reads`); ``through_rows`` reads them through the subject's rows
        where its table has no key (:meth:`_row_of`). ``unwinds`` gains the UNWIND of each
        property of many values the group reads (:meth:`_value_of`); None where an UNWIND has no
        place (an OPTIONAL's, MINUS's or EXISTS's group)."""
        named: dict[str, str] = {}
        keys: dict[str, tuple] = {v: (iri,) for v, iri in group.pins.items()}
        conditions: list[CypherExpr] = []
        edges: list[tuple[str, RelPattern, str]] = []
        nodes: list[str] = []
        bound_before = set(bindings)

        def node(term: Any) -> str:
            var = self._subject_node(term, named, keys)
            if var not in nodes:
                nodes.append(var)
            return var

        for i, (s, p, o) in enumerate(group.triples):
            if _is_axiom(p, o):
                closure = _closure_path(p)
                axiom = self._axiom_node(labels, "_closure" if closure else "_axioms")
                nodes.append(axiom)
                conditions.extend(
                    self._closure_conditions(axiom, s, closure, o, bindings)
                    if closure
                    else self._axiom_conditions(axiom, s, p, o, bindings)
                )
                continue
            sv = node(s)
            if isinstance(p, _LinkOf):
                kinds = [t for iri in p.args for t in _edge_types(str(iri), self.vocab)]
                edges.append((sv, RelPattern(p.name, kinds, None, None, "right"), node(o)))
                continue
            if isinstance(p, Path):
                path = _path_expr(p, self.vocab)
                rel = RelPattern(None, [], None, None, "right", path=path, mode=PathMode.REACH)
                edges.append((sv, rel, node(o)))
                continue
            if _is_var(p):
                if not _is_var(o):
                    raise SparqlRefused(
                        "A variable predicate with a constant object is not supported"
                    )
                read = (reads or {})[i]
                row = self._row_of(sv, labels, conditions, nodes) if through_rows else sv
                bindings[str(p)] = (IriConst(read.iri), None)
                if read.constant is not None:
                    _bind_iri(str(o), read.constant, bindings)
                elif read.property is not None:
                    value = Property(Variable(row), read.property)
                    conditions.extend(self._read_value(str(o), value, read.datatype, bindings))
                else:
                    if str(o) in bindings:
                        raise _NoSolution
                    rel = RelPattern(None, [read.rel_type], None, None, "right")  # type: ignore[list-item]
                    edges.append((row, rel, node(o)))
                continue
            iri = str(p)
            if iri == RDF_TYPE:
                if _is_var(o):
                    try:
                        if str(o) in labels:
                            raise _NoSolution  # a class is no subject of the data
                        if labels[sv] not in self.vocab.classes_of:
                            raise _NoSolution  # a session node of no class (REQ-2135)
                        _bind_iri(str(o), self.vocab.classes_of[labels[sv]][0], bindings)
                    except _NoSolution:
                        if not optional:
                            raise
                        conditions.append(Literal(False, "boolean"))  # it did not match
                continue
            if iri in self.vocab.edges:
                ov = node(o)
                # The relationship joining the two labels as assigned (_holds): an object
                # property's term is the edge of several (REQ-2163, amended 2026-12-09).
                rel_type = next(
                    ep.rel_type
                    for ep in self.vocab.edges[iri]
                    if ep.source == labels[sv] and ep.target == labels[ov]
                )
                edges.append((sv, RelPattern(None, [rel_type], None, None, "right"), ov))
                continue
            cp = self._column(iri, labels[sv])
            value = self._value_of(sv, labels[sv], cp.prop, iri, unwinds)
            if _is_var(o):
                if str(o) in labels:
                    conditions.append(Literal(False, "boolean"))  # a node is no value
                else:
                    try:
                        conditions.extend(self._read_value(str(o), value, cp.datatype, bindings))
                    except _NoSolution:
                        if not optional:
                            raise
                        conditions.append(Literal(False, "boolean"))  # it did not match
            else:
                conditions.append(Binary("=", value, _literal(o)))

        graphs = self._graphs_of(group, named, keys)
        self._graph_of.update(graphs)
        for var, (iri,) in keys.items():
            conditions.extend(self._key_conditions(var, labels[var], iri, graphs.get(var)))
        if self.vocab.session is not None:
            conditions.extend(self._session_conditions(group, labels, graphs, nodes, bound_before))
        for a, b in group.same:
            if a in labels and b in labels:
                conditions.append(self._same_term(a, b, labels))
            else:
                conditions.append(self._equal_to(RdfVariable(a), RdfVariable(b), bindings, labels))
        for var, expr in group.binds:
            if var in self._columns:
                conditions.append(self._given_column(var, expr, bindings))
            elif deferred is not None and not _free_vars(expr) <= {*bindings, *labels}:
                deferred.binds.append((var, expr))
            else:
                bindings[var] = self._bound(var, expr, bindings, labels)
        if deferred is not None:
            deferred.filters.extend(group.filters)
        else:
            for f in group.filters:
                conditions.append(self.expr(f, bindings, labels))
                if not optional:
                    _holds_somewhere(conditions[-1])

        placed_before = set(self._placed)
        matches = self._clauses(nodes, edges, labels, optional)
        if optional:
            # Its EXISTS, NOT EXISTS and MINUS patterns are its own conditions: the OPTIONAL
            # matches where they hold (SPARQL 1.1, 18.5 LeftJoin), read before its variables are
            # unbound where it does not.
            try:
                conditions.extend(self._tested(group, labels, bindings))
            except _NoSolution:
                conditions.append(Literal(False, "boolean"))  # it never matches
            conditions = self._optional_bindings(
                [v for v in nodes if v not in placed_before],
                matches,
                conditions,
                [v for v in bindings if v not in bound_before],
                bindings,
                labels,
            )
        where = None
        if conditions:
            cond = conditions[0]
            for c in conditions[1:]:
                cond = Binary("AND", cond, c)
            where = WhereClause(cond)
        return MatchStep(matches, where)

    # -- variable predicates --------------------------------------------------------------

    def predicate_reads(
        self,
        group: _Group,
        labels: dict[str, str],
        mods: dict,
        aggregation: "_Aggregation | None",
    ) -> list[tuple[_Group, dict[str, str], dict[int, Predicate], bool]]:
        """The UNION ALL parts of one interpretation of ``group``, each its group, its labels, the
        predicate each variable predicate stands for and whether it reads them through the rows of
        a subject with no key: ``?s ?p ?o`` is the union of ``?s <iri> ?o`` over the subject's
        predicates, so each part reads a table, or an edge along its registered relationship, as
        naming that predicate does. Only a lone triple, whose ?p and ?o nothing else reads, answers
        row by row for a subject with no key."""
        parts = []
        for flat, flat_labels in self._without_optional_predicates(group, labels):
            lone = aggregation is None and flat is group and self._is_lone(flat, flat_labels, mods)
            for part_labels, reads in self._choices(flat, flat_labels):
                parts.append((flat, part_labels, reads, not lone))
        return parts

    def _is_lone(self, group: _Group, labels: dict[str, str], mods: dict) -> bool:
        """Whether nothing but its own triple reads each variable predicate's ?p and ?o."""
        counts = collections.Counter(
            str(t) for triple in group.triples for t in triple if _is_var(t)
        )
        read_elsewhere = {
            *(v for e in group.filters for v in _expr_vars(e)),
            *(v for _, e in group.binds for v in _expr_vars(e)),
            *(v for c in mods.get("order", []) for v in _expr_vars(c.expr)),
            *(v for o in group.optionals for v in _bound_vars(o)),
            *(v for t in (*group.present, *group.absent) for v in _all_vars(t)),
            *group.columns(),
        }

        def own(var: Any) -> bool:
            return (
                _is_var(var)
                and counts[str(var)] == 1
                and str(var) not in read_elsewhere
                and str(var) not in labels
            )

        return all(own(p) and own(o) for _, p, o in group.triples if _is_var(p))

    def _without_optional_predicates(
        self, group: _Group, labels: dict[str, str]
    ) -> list[tuple[_Group, dict[str, str]]]:
        """``group`` with each OPTIONAL holding a variable predicate gone, as the groups whose
        solutions together are its own: one with the OPTIONAL's pattern required, whose parts are
        its predicates, and one where it did not match. A LEFT JOIN of a union is no union of LEFT
        JOINs: a part per predicate would leave a row of unbound values for each that did not."""
        for i, opt in enumerate(group.optionals):
            if not _reads_a_variable_predicate(opt):
                continue
            before, after = group.optionals[:i], group.optionals[i + 1 :]
            opt_labels = self._optional_labels(opt, labels)
            if opt_labels is None:
                return self._without_optional_predicates(
                    dataclasses.replace(group, optionals=[*before, *after]), labels
                )
            required = dataclasses.replace(
                group,
                triples=[*group.triples, *opt.triples],
                filters=[*group.filters, *opt.filters],
                binds=[*group.binds, *opt.binds],
                optionals=[*before, *opt.optionals, *after],
                absent=[*group.absent, *opt.absent],
                present=[*group.present, *opt.present],
                graph_nodes=[*group.graph_nodes, *opt.graph_nodes],
                aliases={},
                pins={**group.pins, **opt.pins},
                same=[*group.same, *opt.same],
                calls=list(group.calls),
            )
            unmatched = dataclasses.replace(
                group, optionals=[*before, *after], absent=[*group.absent, opt]
            )
            return [
                *self._without_optional_predicates(required, {**labels, **opt_labels}),
                *self._without_optional_predicates(unmatched, labels),
            ]
        return [(group, labels)]

    def _optional_labels(self, opt: _Group, labels: dict[str, str]) -> dict[str, str] | None:
        """The one interpretation of the OPTIONAL ``opt`` under ``labels``; None where it has none,
        as a property of one table of a class term has of its other tables: it matches nothing
        there, so its variables are unbound (SPARQL 1.1, 18.5 LeftJoin)."""
        found = self.interpretations(opt, labels)
        if not found:
            return None
        if len(found) != 1:
            raise SparqlRefused(
                "An OPTIONAL whose nodes could be of several classes is not supported; "
                "give them a class"
            )
        inner = {v for o in opt.optionals for v in _bound_vars(o)}
        if any(v in inner for f in opt.filters for v in _expr_vars(f)):
            raise SparqlRefused(
                "A FILTER in an OPTIONAL naming a variable an OPTIONAL inside it binds is not "
                "supported"
            )
        if any(v in inner for t in (*opt.present, *opt.absent) for v in _all_vars(t)):
            raise SparqlRefused(
                "An EXISTS, NOT EXISTS or MINUS in an OPTIONAL naming a variable an OPTIONAL "
                "inside it binds is not supported"
            )
        return found[0]

    def _value_vars(self, group: _Group) -> set[str]:
        """The variables a named column of ``group`` binds, or a command's column: values, so no
        edge's object."""
        return group.columns() | {
            str(o)
            for _, p, o in group.triples
            if _is_var(o) and not isinstance(p, Path) and str(p) in self.vocab.columns
        }

    def _bound(self, var: str, expr: Any, bindings, labels) -> tuple[CypherExpr, str | None]:
        """What BIND(``expr`` AS ?``var``) binds. A variable is bound as what it is: a subject of
        a variable predicate's edge stays a subject, and a value keeps its datatype."""
        if isinstance(expr, _LinkIri):
            return expr.bound(), None
        if isinstance(expr, RdfVariable):
            if str(expr) in bindings:
                if str(expr) in self._opened:
                    self._opened.add(var)
                return bindings[str(expr)]
            if str(expr) in labels and str(expr) in self._opened:
                self._opened.add(var)
                return Variable(str(expr)), None
        return self.expr(expr, bindings, labels), None

    def _choices(
        self, group: _Group, labels: dict[str, str], fixed: dict[str, str] | None = None
    ) -> list[tuple[dict[str, str], dict[int, Predicate]]]:
        """Each way of reading ``group``'s variable predicates, as its labels and the predicate of
        each triple's place: one predicate IRI per variable, ``fixed`` holding those already
        chosen, each triple reading that IRI of its subject."""
        named: dict[str, str] = {}
        keys: dict[str, tuple] = {}
        values = self._value_vars(group)
        triples: dict[str, list[tuple[int, str, list[tuple[Predicate, str | None]]]]] = {}
        for i, (s, p, o) in enumerate(group.triples):
            if _is_axiom(p, o):
                continue
            subject = self._subject_node(s, named, keys)
            if isinstance(p, Path) or (not _is_var(p) and str(p) in self.vocab.edges):
                self._subject_node(o, named, keys)
            if not _is_var(p):
                continue
            if str(p) in labels:
                return []  # a predicate is a vocabulary IRI, and no subject of the data
            if not _is_var(o):
                raise SparqlRefused("A variable predicate with a constant object is not supported")
            reads = self._reads_of(labels[subject], labels.get(str(o)), str(o) in values)
            if len(reads) > self.allowed:
                raise SparqlRefused(
                    union_refusal(
                        f"A variable predicate on {self._node(labels[subject]).label} reads "
                        f"{len(reads)} mapped predicates",
                        self.limit,
                        self.allowed,
                    )
                    + "; name the predicate, or raise the limit (graph.union_limit)"
                )
            triples.setdefault(str(p), []).append((i, str(o), reads))
        axes = []
        for var, reading in triples.items():
            iris = list(dict.fromkeys(r.iri for r, _ in reading[0][2]))
            for _, _, reads in reading[1:]:
                iris = [iri for iri in iris if any(r.iri == iri for r, _ in reads)]
            if fixed is not None and var in fixed:
                iris = [iri for iri in iris if iri == fixed[var]]
            axis = []
            for iri in iris:
                each = [
                    [(i, obj, r, t) for r, t in reads if r.iri == iri] for i, obj, reads in reading
                ]
                axis.extend(itertools.product(*each))
            axes.append(axis)
        parts: list[tuple[dict[str, str], dict[int, Predicate]]] = []
        for combo in itertools.product(*axes):
            chosen = [read for axis_read in combo for read in axis_read]
            ends = _ends_of(chosen)
            if ends is None:
                continue
            parts.append(({**labels, **ends}, {i: read for i, _, read, _ in chosen}))
            if len(parts) > self.allowed:
                raise SparqlRefused(
                    union_refusal(
                        "The variable predicates of a pattern read "
                        f"{len(parts)} combinations of predicates",
                        self.limit,
                        self.allowed,
                    )
                    + "; name a predicate, or raise the limit (graph.union_limit)"
                )
        return parts

    def _reads_of(
        self, label: str, object_label: str | None, value_only: bool
    ) -> list[tuple[Predicate, str | None]]:
        """Each predicate of ``label`` a variable predicate stands for, with the label of its
        object where that is a node: an edge's target, whose subjects the role can name. An object
        that is a node of ``object_label`` is only an edge's; one a column reads elsewhere
        (``value_only``) is only a column's."""
        if object_label is not None:
            return [
                (Predicate(iri, rel_type=ep.rel_type), ep.target)
                for iri, ep in self.vocab.edges_of.get(label, [])
                if ep.target == object_label and self._node(ep.target).key_readable
            ]
        out: list[tuple[Predicate, str | None]] = [
            (Predicate(iri, property=cp.prop, datatype=cp.datatype), None)
            for iri, cp in self.vocab.columns_of.get(label, [])
        ]
        if value_only:
            return out
        if label in self.vocab.classes_of:  # a session node of no class has no rdf:type (REQ-2135)
            out[:0] = [
                (Predicate(RDF_TYPE, constant=c), None) for c in self.vocab.classes_of[label]
            ]
        # REQ-2376: the edge a variable predicate stands for is a hop no predicate names -- its
        # target within the domains the domain filter selects. An object a class or predicate
        # names (``object_label``, above) is governed by the role alone.
        out += [
            (Predicate(iri, rel_type=ep.rel_type), ep.target)
            for iri, ep in self.vocab.edges_of.get(label, [])
            if self._node(ep.target).key_readable and self._lm.wildcard_reaches(ep.target)
        ]
        return out

    def _row_of(
        self, subject: str, labels: dict[str, str], conditions: list[CypherExpr], nodes: list[str]
    ) -> str:
        """The node a variable predicate of ``subject`` reads. A subject of a table with a
        registered key is one row, the one matched, as is one whose key the role is not served,
        which no query can name. One of a table with none is every row its
        name names, so the read joins them, a join the guard refuses by the table's name (V002)
        unless the role may join outside the relationships."""
        nm = self._node(labels[subject])
        if nm.pk_columns or not nm.key_readable:
            return subject
        row = f"_r{self._rows}"
        self._rows += 1
        labels[row] = labels[subject]
        nodes.append(row)
        conditions.append(self._same_node(subject, row, labels))
        return row

    def _read_value(
        self,
        var: str,
        value: CypherExpr,
        datatype: str | None,
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """``var`` is the column ``value``: bound to it, or equal to what it is bound to."""
        bound = bindings.get(var)
        if bound is None:
            bindings[var] = (value, datatype)
            return [IsNull(value, negated=True, implied=True)]
        if var in self._columns:
            return [
                IsNull(value, negated=True, implied=True),
                self._joined_column(var, value, datatype, bindings),
            ]
        if isinstance(bound[0], IriConst):
            raise _NoSolution  # an IRI is no column's value
        if _kind_of(bound[1]) != _kind_of(datatype):
            raise _NoSolution
        return [Binary("=", value, bound[0])]

    # -- commands (REQ-2402) ----------------------------------------------------------------

    def _called(
        self,
        group: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> tuple[list[ProcedureCall | WithClause], list[CypherExpr]]:
        """``group``'s commands as the steps its patterns go on from -- each call, and the WITH that
        carries their columns -- with each column bound to the variable of its name; and the
        conditions joining a column two of them have."""
        self._columns = {}
        predicates = {str(p) for _, p, _ in group.triples if _is_var(p)}
        steps: list[ProcedureCall | WithClause] = []
        carried: list[str] = []
        conditions: list[CypherExpr] = []
        for n, call in enumerate(group.calls):
            yields = [(name, f"__c{n}_{i}") for i, (name, _) in enumerate(call.columns)]
            steps.append(
                ProcedureCall(call.name, [Literal(v, "value") for v in call.values], yields)
            )
            for (name, datatype), (_, var) in zip(call.columns, yields, strict=True):
                if name in labels or name in predicates:
                    raise SparqlRefused(
                        f"?{name} is a column of {call.iri}, a value: it can't also be a subject "
                        "or a predicate here; rename the pattern's variable"
                    )
                carried.append(var)
                if name in self._columns:
                    conditions.append(
                        self._joined_column(name, Variable(var), datatype, bindings, nullable=True)
                    )
                else:
                    bindings[name] = (Variable(var), datatype)
                    self._columns[name] = call.iri
        if carried:
            steps.append(WithClause([ReturnItem(Variable(v), v, name=v) for v in carried]))
        return steps, conditions

    def _joined_column(
        self,
        var: str,
        value: CypherExpr,
        datatype: str | None,
        bindings: dict[str, tuple[CypherExpr, str | None]],
        nullable: bool = False,
    ) -> CypherExpr:
        """Whether ``value`` joins the command's column ``var``: equal to it, or the command's row
        leaves it unbound, and the solution then holds ``value`` (SPARQL 18.3, compatible
        mappings). ``nullable``: ``value`` is a command's column too, unbound in turn."""
        column, held = bindings[var]
        alike = _kind_of(held) == _kind_of(datatype)
        if not alike and nullable:
            raise SparqlRefused(
                f"?{var} is a column of two commands, a {held} of one and a {datatype} of the other"
            )
        if not alike:
            bindings[var] = (value, datatype)
            return IsNull(column, negated=False)
        bindings[var] = (FunctionCall("coalesce", [column, value]), datatype)
        joins = _either(IsNull(column, negated=False), Binary("=", column, value))
        return _either(IsNull(value, negated=False), joins) if nullable else joins

    def _given_column(
        self, var: str, given: Any, bindings: dict[str, tuple[CypherExpr, str | None]]
    ) -> CypherExpr:
        """A VALUES row's term for a command's column ``var``: the rows it joins."""
        if isinstance(given, URIRef):
            return self._joined_column(var, IriConst(str(given)), None, bindings)
        if not isinstance(given, RdfLiteral):
            raise SparqlRefused(
                f"BIND(... AS ?{var}): ?{var} is already a column of {self._columns[var]}"
            )
        datatype = str(given.datatype) if given.datatype is not None else f"{XSD}string"
        return self._joined_column(var, _literal(given), datatype, bindings)

    def _exists(
        self,
        wanted: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> CypherExpr:
        """That some predicate of the pattern ``wanted`` matches the row."""
        terms: list[CypherExpr] = []
        for guard, variant in self._unbound_cases(wanted, labels, bindings):
            if variant is None:
                continue
            cases = self._presences(variant, labels, bindings)
            if not cases:
                continue
            if any(c is _ALWAYS for c in cases):
                if guard is None:
                    return Literal(True, "boolean")
                terms.append(guard)
                continue
            out = cases[0]
            for c in cases[1:]:
                out = Binary("OR", out, c)
            terms.append(out if guard is None else Binary("AND", guard, out))
        if not terms:
            raise _NoSolution
        out = terms[0]
        for t in terms[1:]:
            out = Binary("OR", out, t)
        return out

    def _unbound_cases(
        self,
        inner: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[tuple[CypherExpr | None, _Group | None]]:
        """The pattern ``inner`` as read in each case of which of its variables only an OPTIONAL
        binds (``unbound_free``) are unbound: the case's condition (None where there is no such
        variable), and the pattern with each unbound one its own; None for a MINUS that then
        shares no variable with the solution, and so removes none of it."""
        held = [v for v in inner.unbound_free if v in labels or v in bindings]
        if not held:
            return [(None, inner)]
        out: list[tuple[CypherExpr | None, _Group | None]] = []
        for unbound in itertools.product((False, True), repeat=len(held)):
            guard: CypherExpr | None = None
            for var, null in zip(held, unbound, strict=True):
                value = self._key_of(var, labels) if var in labels else bindings[var][0]
                test = IsNull(value, negated=not null)
                guard = test if guard is None else Binary("AND", guard, test)
            nulls = {v for v, null in zip(held, unbound, strict=True) if null}
            if inner.shared is not None and not inner.shared - nulls:
                out.append((guard, None))
                continue
            variant = _copied(inner)
            for var in sorted(nulls):
                _renamed(variant, var, f"__free{self._frees}")
                self._frees += 1
            variant.unbound_free = ()
            out.append((guard, variant))
        return out

    def _tested(
        self,
        group: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """The conditions of ``group``'s own EXISTS, NOT EXISTS and MINUS patterns, read once its
        nodes are placed. Raises where one never holds."""
        out: list[CypherExpr] = []
        for opt in group.absent:
            out.extend(self._absent(opt, labels, bindings))
        for wanted in group.present:
            out.append(self._exists(wanted, labels, bindings))
        return out

    def _absent(
        self,
        opt: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """The conditions that no predicate of the OPTIONAL ``opt`` matches the row, each read
        where its own column or edge is. Raises where one always does."""
        out: list[CypherExpr] = []
        for guard, variant in self._unbound_cases(opt, labels, bindings):
            if variant is None:
                continue  # it removes none of these rows
            presences = self._presences(variant, labels, bindings)
            if any(c is _ALWAYS for c in presences):
                if guard is None:
                    raise _NoSolution  # the pattern matches every row
                presences = [guard]
            elif guard is not None:
                presences = [Binary("AND", guard, present) for present in presences]
            out.extend(
                Case(None, [(present, Literal(False, "boolean"))], Literal(True, "boolean"))
                for present in presences
            )
        return out

    def _presences(
        self,
        opt: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """That the pattern ``opt`` matches the row, one condition per predicate it may read;
        ``_ALWAYS`` for one that holds of every row, with nothing to read."""
        own_labels = self._optional_labels(opt, labels)
        if own_labels is None:
            return []
        opt_labels = {**labels, **own_labels}
        self._opened |= _opened_vars(opt)
        fixed = {v: b[0].iri for v, b in bindings.items() if isinstance(b[0], IriConst)}
        out: list[CypherExpr] = []
        for part_labels, reads in self._choices(opt, opt_labels, fixed):
            placed = set(self._placed)
            local = dict(bindings)
            try:
                step = self.lower_group(
                    dataclasses.replace(opt, optionals=[]),
                    part_labels,
                    local,
                    optional=False,
                    reads=reads,
                )
                tested = self._tested(opt, part_labels, local)
            except _NoSolution:
                continue
            finally:
                self._placed = placed
            where = step.where.expression if step.where is not None else None
            for t in tested:
                where = t if where is None else Binary("AND", where, t)
            if opt.asked and where is not None:
                for e in walk(where):
                    if isinstance(e, IsNull):
                        e.implied = False
            if step.matches:
                out.append(SubqueryExpr("EXISTS", _exists_body(step.matches, where)))
            elif where is not None:
                out.append(where)
            else:
                out.append(_ALWAYS)  # holds of every row: the pattern always matches
        return out

    # -- the ontology's axioms (REQ-2163) -------------------------------------------------

    def expand_axiom_joins(self, group: _Group) -> list[_Group]:
        """``group``, with each variable it shares between the ontology's axioms and instance data
        -- a class an instance has (``?x a ?c``) or a predicate it has (``?x ?p ?v``) -- fixed to
        each of the role's class terms or property terms in turn: one group each, which the axiom
        patterns (read in SQL, from ontology._axioms and _closure) keep or answer nothing for. An
        instance's classes and predicates are the role's vocabulary, so a table the role cannot
        read gives none."""

        def names(*terms: Any) -> set[str]:
            return {str(t) for t in terms if _is_var(t)}

        axiom_vars: set[str] = set()
        data_vars: set[str] = set()
        for s, p, o in group.triples:
            if _is_axiom(p, o):
                axiom_vars |= names(s, o)
            else:
                data_vars |= names(s, o) | (set() if isinstance(p, Path) else names(p))
        shared = sorted(axiom_vars & data_vars)
        if not shared:
            return [group]
        root = f"{self.vocab.base}/vocab/term/"
        candidates: list[list[str]] = []
        for var in shared:
            as_class = any(
                not _is_axiom(p, o) and str(p) == RDF_TYPE and _is_var(o) and str(o) == var
                for _s, p, o in group.triples
            )
            as_predicate = any(
                not _is_axiom(p, o) and _is_var(p) and str(p) == var for _s, p, o in group.triples
            )
            if as_class == as_predicate:
                raise SparqlRefused(
                    f"?{var} joins the ontology's axioms to instance data, and is not a class an "
                    "instance has (?x a ?c) or a predicate it has (?x ?p ?v)"
                )
            terms = self.vocab.classes if as_class else self.vocab.columns
            candidates.append(sorted(iri for iri in terms if iri.startswith(root)))
        expanded = []
        for combo in itertools.product(*candidates):
            fixed = {var: URIRef(iri) for var, iri in zip(shared, combo)}

            def put(x: Any) -> Any:
                return fixed.get(str(x), x) if _is_var(x) else x

            given = {RdfVariable(var): iri for var, iri in fixed.items()}
            expanded.append(
                dataclasses.replace(
                    group,
                    triples=[(put(s), put(p), put(o)) for s, p, o in group.triples],
                    filters=list(group.filters),
                    binds=[*group.binds, *((var, iri) for var, iri in fixed.items())],
                    optionals=list(group.optionals),
                    absent=[_substituted(a, given) for a in group.absent],
                    present=[_substituted(w, given) for w in group.present],
                    calls=list(group.calls),
                )
            )
        return expanded

    def _axiom_node(self, labels: dict[str, str], table: str) -> str:
        """A fresh node of ``table`` (ontology._axioms, one row of which is one triple, or
        ontology._closure, one row of which is one kind-of pair)."""
        label = self._lm.sql_only_tables.get((ONTOLOGY_DOMAIN_ID, table))
        if label is None:
            raise SparqlRefused("The ontology's axioms are not readable here")
        var = f"_ax{self._axioms}"
        self._axioms += 1
        labels[var] = label
        return var

    def _table_iris(self) -> dict[int, str]:
        """The class IRI of each table the role reads (the vocabulary's own: its table class
        first), by table id -- what an rdfs:domain row of a table is answered as (REQ-2163)."""
        return {
            self._lm.nodes[label].table_id: iris[0]
            for label, iris in self.vocab.classes_of.items()
            if label in self._lm.nodes
        }

    def _term_name(self, iri: str) -> str | None:
        """The name of the term ``iri`` is the vocabulary IRI of; None for any other IRI."""
        root = f"{self.vocab.base}/vocab/term/"
        return unquote(iri[len(root) :]) if iri.startswith(root) else None

    def _axiom_conditions(
        self,
        var: str,
        s: Any,
        p: Any,
        o: Any,
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """The row ``var`` states the triple ``s p o``: its predicate, and its subject and object
        each the term, IRI or literal written, or bound to (or by) a variable."""
        iri = str(p)
        conditions: list[CypherExpr] = [
            Binary("=", Property(Variable(var), "predicate"), Literal(iri, "string"))
        ]
        if iri == RDF_TYPE:
            conditions.append(
                Binary("=", Property(Variable(var), "object_iri"), Literal(str(o), "string"))
            )
            objects: tuple[CypherExpr | None, str] = (None, _TERM)
        else:
            kind = _AXIOM_OBJECTS[iri]
            value: CypherExpr = (
                TermIri(Property(Variable(var), "object"))
                if kind == _TERM
                else AxiomObject(var, self._table_iris() if iri == f"{RDFS}domain" else {})
                if kind == _EITHER
                # Compared, never cast: the column holds labels and definitions on other rows. A
                # CASE, as in _either: one value no comparison beside it can split.
                else Case(
                    None,
                    [
                        (
                            Binary(
                                "=",
                                Property(Variable(var), "object_literal"),
                                Literal("true", "string"),
                            ),
                            Literal(True, "boolean"),
                        )
                    ],
                    Literal(False, "boolean"),
                )
                if kind == _BOOLEAN
                else Property(Variable(var), "object_literal")
            )
            objects = (value, kind)
        if iri == f"{RDFS}domain":
            # A table class is the object of a row of object_table_id, for a table the role reads.
            table_id = Property(Variable(var), "object_table_id")
            tables = self._table_iris()
            conditions.append(
                _either(
                    IsNull(table_id, negated=False),
                    _any_of(table_id, list(tables)) if tables else Literal(False, "boolean"),
                )
            )
        conditions += self._axiom_position(
            s, TermIri(Property(Variable(var), "subject")), _TERM, bindings
        )
        if objects[0] is not None:
            conditions += self._axiom_position(o, objects[0], objects[1], bindings)
        return conditions

    def _closure_conditions(
        self,
        var: str,
        s: Any,
        closure: tuple[str, bool],
        o: Any,
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """The ontology._closure row ``var`` pairs ``s`` with ``o`` by ``closure``'s predicate,
        through one or more kind-of steps when it is ``+``."""
        predicate, one_or_more = closure
        conditions: list[CypherExpr] = [
            Binary("=", Property(Variable(var), "predicate"), Literal(predicate, "string"))
        ]
        if one_or_more:
            conditions.append(Binary(">=", Property(Variable(var), "hops"), Literal(1, "number")))
        for x, column in ((s, "subject"), (o, "object")):
            conditions += self._axiom_position(
                x, TermIri(Property(Variable(var), column)), _TERM, bindings
            )
        return conditions

    def _axiom_position(
        self,
        x: Any,
        value: CypherExpr,
        kind: str,
        bindings: dict[str, tuple[CypherExpr, str | None]],
    ) -> list[CypherExpr]:
        """``x`` -- a variable, a term's IRI, another IRI or a literal -- is the ``value`` an axiom
        row holds at one position."""
        boolean = f"{XSD}boolean"
        if _is_var(x):
            name = str(x)
            if name in self._columns:
                datatype = boolean if kind == _BOOLEAN else f"{XSD}string"
                return [self._joined_column(name, value, datatype, bindings)]
            if name in bindings:
                held, held_type = bindings[name]
                if (kind == _BOOLEAN) != (held_type == boolean):
                    return [Literal(False, "boolean")]  # a boolean is no string and no IRI
                return [Binary("=", value, held)]
            bindings[name] = (value, boolean if kind == _BOOLEAN else None)
            return [IsNull(value, negated=True)] if not isinstance(value, AxiomObject) else []
        if isinstance(x, URIRef):
            term = self._term_name(str(x))
            if kind in (_LITERAL, _BOOLEAN) or (term is None and kind == _TERM):
                return [Literal(False, "boolean")]
            if term is not None:
                return [Binary("=", value, Literal(term, "string"))]
            assert isinstance(value, AxiomObject)
            table_ids = [i for i, c in value.table_iris.items() if c == str(x)]
            match: CypherExpr = Binary(
                "=", Property(Variable(value.node), "object_iri"), Literal(str(x), "string")
            )
            if table_ids:
                match = _either(
                    match,
                    Binary(
                        "=",
                        Property(Variable(value.node), "object_table_id"),
                        Literal(table_ids[0], "number"),
                    ),
                )
            return [match]
        if isinstance(x, RdfLiteral) and kind == _LITERAL:
            return [Binary("=", value, Literal(str(x), "string"))]
        if isinstance(x, RdfLiteral) and kind == _BOOLEAN and isinstance(x.value, bool):
            return [Binary("=", value, _literal(x))]
        return [Literal(False, "boolean")]

    def _optional_bindings(
        self,
        new_nodes: list[str],
        matches: list[MatchClause],
        conditions: list[CypherExpr],
        bound: list[str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
        labels: dict[str, str],
    ) -> list[CypherExpr]:
        """An OPTIONAL binds its variables only where it matches as a whole: each it binds is
        unbound where it does not. Where it reaches a node of its own, it matched where that node
        joined (its conditions join it); where it reads only subjects already matched, it has no
        join of its own, and matched where its conditions hold, which then filter no row. The
        conditions left for its join."""
        if new_nodes:
            matched: CypherExpr = IsNull(self._key_of(new_nodes[0], labels), negated=True)
        elif not matches:
            if not conditions:
                return conditions
            matched = conditions[0]
            for c in conditions[1:]:
                matched = Binary("AND", matched, c)
            conditions = []
        else:
            # Edges between subjects already matched: no row of their own, it matched where they
            # exist between the two rows (#303).
            matched = SubqueryExpr("EXISTS", _exists_body(matches, None))
            for c in conditions:
                matched = Binary("AND", matched, c)
            matches.clear()
            conditions = []
        for var in bound:
            value, datatype = bindings[var]
            if (
                isinstance(value, Case)
                and value.subject is None
                and value.default is None
                and all(isinstance(v, IriConst) for _, v in value.whens)
            ):
                # A choice of IRIs stays one: each where the OPTIONAL matched and it is the one.
                whens: list[tuple[CypherExpr, CypherExpr]] = [
                    (Binary("AND", matched, c), v) for c, v in value.whens
                ]
            else:
                whens = [(matched, value)]
            bindings[var] = (Case(None, whens, None), datatype)
        return conditions

    def _clauses(
        self,
        nodes: list[str],
        edges: list[tuple[str, RelPattern, str]],
        labels: dict[str, str],
        optional: bool,
    ) -> list[MatchClause]:
        """The group's patterns, each joining the statement through a node already in it."""

        def n(var: str) -> NodePattern:
            return NodePattern(var, [labels[var]], {})

        placed: set[str] = set(self._placed)
        clauses: list[MatchClause] = []
        pending = list(edges)
        while pending:
            # The next pattern is one that joins through a node already placed, when one does.
            i = next((i for i, (s, _, o) in enumerate(pending) if s in placed or o in placed), 0)
            s, rel, o = pending.pop(i)
            if o in placed and s not in placed:
                # Written from the placed end: an edge the other way round, a path inverted.
                if rel.path is not None:
                    back = RelPattern(
                        None, [], None, None, "right", path=_inverse(rel.path), mode=rel.mode
                    )
                else:
                    back = RelPattern(rel.variable, rel.types, None, None, "left")
                pattern = PathPattern([n(o), n(s)], [back])
            else:
                pattern = PathPattern([n(s), n(o)], [rel])
            clauses.append(MatchClause(pattern, None, optional=optional))
            placed.update((s, o))
        for var in nodes:
            if var not in placed:
                clauses.append(MatchClause(PathPattern([n(var)], []), None, optional=optional))
                placed.add(var)
        self._placed |= placed
        return clauses

    def _session_conditions(
        self,
        group: _Group,
        labels: dict[str, str],
        graphs: dict[str, str],
        nodes: list[str],
        bound_before: set[str],
    ) -> list[CypherExpr]:
        """Where each session node of ``group`` is read (REQ-2135, amended 2026-11-23): in its
        GRAPH pattern's graph, which tags it, or in the default graph, tagged by none; and under
        one label only, the first of the labels its triples allow that it carries -- a node of
        two classes is one subject. A subject whose class is a variable is read under each of
        its classes, one solution each."""
        session = self.vocab.session
        assert session is not None
        admissible, _ = self._admissible(group, {})
        typed = {
            str(s)
            for s, p, o in group.triples
            if _is_var(s) and isinstance(p, URIRef) and str(p) == RDF_TYPE and _is_var(o)
        }
        tags = sorted(set(session.tags.values()))
        out: list[CypherExpr] = []
        for var in nodes:
            label = labels.get(var)
            if label is None or label not in session.labels or var in bound_before:
                continue
            node = Variable(var)
            if var in graphs:
                tag = session.tags.get(graphs[var])
                if tag is None:
                    out.append(Literal(False, "boolean"))  # the session holds no such graph
                elif tag != label:
                    out.append(LabelPredicate(node, [tag]))
            else:
                out.extend(Unary("NOT", LabelPredicate(node, [t])) for t in tags)
            if var in typed:
                continue
            out.extend(
                Unary("NOT", LabelPredicate(node, [before]))
                for before in admissible.get(var, [])
                if before < label and (before in self.vocab.classes_of or before in tags)
            )
        return out

    def _value_of(
        self, var: str, label: str, prop: str, iri: str, unwinds: list[UnwindClause] | None
    ) -> CypherExpr:
        """The value ``var`` holds of ``prop``: the property, or, where a session label holds it
        as JSON (many values of one predicate widen to a list, REQ-2135 amended 2026-11-23), one
        of its values, an UNWIND of the property placed in ``unwinds``: a triple of each value,
        one solution each."""
        value: CypherExpr = Property(Variable(var), prop)
        nm = self._node(label)
        if not is_session_node(nm) or dict(nm.property_types).get(prop) != "json":
            return value
        if unwinds is None:
            raise SparqlRefused(
                f"<{iri}> holds several values of a session object, and an OPTIONAL, MINUS or "
                "EXISTS pattern reading such a predicate is not supported"
            )
        item = f"__item{self._items}"
        self._items += 1
        unwinds.append(UnwindClause(value, item))
        return Variable(item)

    def _column(self, iri: str, label: str) -> ColumnPredicate:
        for cp in self.vocab.columns.get(iri, []):
            if cp.label == label:
                return cp
        raise SparqlRefused(f"<{iri}> is no predicate of {label}")

    def _key_conditions(
        self, var: str, label: str, iri: str, graph: str | None = None
    ) -> list[CypherExpr]:
        """``var`` is the row its IRI names: its key columns equal the key values. In a graph
        session an IRI outside the base names the session node it names in ``graph`` (None: the
        default graph), and a model row read from the session is named by its graph identity."""
        session = self.vocab.session
        if self._session_iri(iri):
            assert session is not None
            held = session.nodes_of(iri, graph)
            if not held:
                return [Literal(False, "boolean")]
            return [Binary("=", Property(Variable(var), GRAPH_ID), Literal(held[0], "string"))]
        ref = parse_subject_iri(self.vocab.base, iri)
        nm = self._node(label)
        assert ref is not None  # the interpretation only labels it with the table it names
        if session is not None and label in session.model_tables:
            # provisa.gql.select_builder.node_identity: Label|key, a compound key's values
            # escaped and joined by "|".
            escaped = [str(k).replace("\\", "\\\\").replace("|", "\\|") for k in ref.keys]
            identity = f"{nm.label}|{'|'.join(escaped) if len(escaped) > 1 else ref.keys[0]}"
            return [Binary("=", Property(Variable(var), GRAPH_ID), Literal(identity, "string"))]
        key_columns = subject_key(nm)
        if len(key_columns) != len(ref.keys):
            return [Literal(False, "boolean")]
        by_column = {col: prop for prop, col in nm.properties.items()}
        out: list[CypherExpr] = []
        for col, value in zip(key_columns, ref.keys, strict=True):
            prop = by_column.get(col)
            if prop is None:
                raise SparqlRefused(f"{nm.table_name}'s key column {col} is not readable")
            datatype = next(
                (cp.datatype for _, cp in self.vocab.columns_of[label] if cp.prop == prop), None
            )
            out.append(Binary("=", Property(Variable(var), prop), _typed(value, datatype)))
        return out

    # -- expressions ----------------------------------------------------------------------

    def expr(
        self,
        e: Any,
        bindings: dict[str, tuple[CypherExpr, str | None]],
        labels: dict[str, str],
    ) -> CypherExpr:
        if isinstance(e, RdfVariable):
            name = str(e)
            if name in bindings:
                return bindings[name][0]
            if name in labels:
                raise SparqlRefused(
                    f"?{name} is a subject; compare it with an IRI, or read one of its properties"
                )
            return Literal(None, "null")
        if isinstance(e, RdfLiteral):
            return _literal(e)
        if isinstance(e, URIRef):
            return IriConst(str(e))
        name = e.name
        if name == "RelationalExpression":
            return self._relational(e, bindings, labels)
        if self._is_kind_error(e, bindings, labels):
            return Literal(None, "null")
        if name in ("ConditionalAndExpression", "ConditionalOrExpression"):
            op = "AND" if name == "ConditionalAndExpression" else "OR"
            out = self.expr(e.expr, bindings, labels)
            for other in e.other or []:
                out = Binary(op, out, self.expr(other, bindings, labels))
            return out
        if name == "UnaryNot":
            return Unary("NOT", self.expr(e.expr, bindings, labels))
        if name == "UnaryMinus":
            return Unary("-", self.expr(e.expr, bindings, labels))
        if name == "UnaryPlus":
            return self.expr(e.expr, bindings, labels)
        if name in ("AdditiveExpression", "MultiplicativeExpression"):
            out = self.expr(e.expr, bindings, labels)
            floating = self._is_floating(e.expr, bindings)
            for op, other in zip(e.op or [], e.other or [], strict=True):
                operand = self.expr(other, bindings, labels)
                if op == "/":
                    out = self._divide(out, operand, floating or self._is_floating(other, bindings))
                else:
                    out = Binary(op, out, operand)
                floating = floating or self._is_floating(other, bindings)
            return out
        return self._builtin(e, bindings, labels)

    def _kind(self, arg: Any, bindings, labels) -> str | None:
        """The kind of a variable of a variable predicate in this part (each part knows it):
        ``_IRI`` for a node or an IRI, or a datatype's; None for anything else."""
        if not isinstance(arg, RdfVariable) or str(arg) not in self._opened:
            return None
        side = self._side(arg, bindings, labels)
        if side is None:
            return None
        return _IRI if side[0] != _VALUE else side[1]

    def _is_kind_error(self, e: Any, bindings, labels) -> bool:
        """Whether ``e`` applies to a variable of a variable predicate an operator or function not
        of its kind in this part: SPARQL's error (17.2), which reads as unbound, where the engine
        would refuse the whole statement for one predicate of many."""
        wants = _WANTS.get(e.name)
        if wants is None:
            return False
        operands = [v for k, v in e.items() if k != "_vars"]
        for x in operands:
            for arg in x if isinstance(x, (list, tuple)) else [x]:
                kind = self._kind(arg, bindings, labels)
                if kind is not None and kind not in wants:
                    return True
        return False

    def _side(self, x: Any, bindings, labels) -> tuple[str, Any] | None:
        """What one side of a comparison is when the query is read: an IRI, a node, or a value of
        a kind (None where the query does not say). None where the variable is unbound."""
        if isinstance(x, URIRef):
            return _IRI, str(x)
        if isinstance(x, RdfLiteral):
            return _VALUE, _kind_of(str(x.datatype) if x.datatype else f"{XSD}string")
        if not isinstance(x, RdfVariable):
            return _VALUE, None
        if str(x) in labels:
            return _NODE, str(x)
        bound = bindings.get(str(x))
        if bound is None:
            return None
        if isinstance(bound[0], IriConst):
            return _IRI, bound[0].iri
        if isinstance(bound[0], Variable):
            return _NODE, bound[0].name
        return _VALUE, _kind_of(bound[1])

    def _compare(self, op: str, a: Any, b: Any, bindings, labels) -> CypherExpr | None:
        """``a op b`` where a variable of a variable predicate is a side and its kind in this part
        settles it: SQL holds no IRI, a node is no value, and two values of two kinds are SPARQL's
        error, however a column is typed. None where it is the values' to say."""
        if not (self._kind(a, bindings, labels) or self._kind(b, bindings, labels)):
            return None
        left, right = self._side(a, bindings, labels), self._side(b, bindings, labels)
        if left is None or right is None:
            return None
        equality = op in ("=", "<>")
        tags = {left[0], right[0]}
        if tags == {_VALUE}:
            kinds = (left[1], right[1])
            return Literal(None, "null") if None not in kinds and kinds[0] != kinds[1] else None
        if _VALUE in tags:
            return Literal(op == "<>", "boolean") if equality else Literal(None, "null")
        if not equality:
            return Literal(None, "null")
        if tags == {_IRI}:
            return Literal((left[1] == right[1]) == (op == "="), "boolean")
        if tags == {_NODE}:
            same = self._same_node(left[1], right[1], labels)
        else:
            node, iri = (left, right) if left[0] == _NODE else (right, left)
            same = self._iri_match(node[1], iri[1], labels)
        return same if op == "=" else Unary("NOT", same)

    def _relational(self, e: Any, bindings, labels) -> CypherExpr:
        op: str = {"!=": "<>"}.get(str(e.op), str(e.op))
        if op in ("IN", "NOT IN") and self._kind(e.expr, bindings, labels) is not None:
            found = [self._equal_to(e.expr, x, bindings, labels) for x in e.other]
            out = found[0] if found else Literal(False, "boolean")
            for f in found[1:]:
                out = Binary("OR", out, f)
            return out if op == "IN" else Unary("NOT", out)
        settled = self._compare(op, e.expr, e.other, bindings, labels)
        if settled is not None:
            return settled
        left_var = str(e.expr) if isinstance(e.expr, RdfVariable) else None
        right_var = str(e.other) if isinstance(e.other, RdfVariable) else None
        if left_var in labels and right_var in labels and op in ("=", "<>"):
            assert left_var is not None and right_var is not None
            cond = self._same_node(left_var, right_var, labels)
            return cond if op == "=" else Unary("NOT", cond)
        if (
            left_var is not None
            and left_var in labels
            and isinstance(e.other, URIRef)
            and op in ("=", "<>")
        ):
            cond = self._iri_match(left_var, str(e.other), labels)
            return cond if op == "=" else Unary("NOT", cond)
        if op in ("IN", "NOT IN"):
            # rdflib writes an empty list, ``IN ()``, as rdf:nil: a list of no item.
            listed = [] if e.other == RDF_NIL else e.other
            items = ListLiteral([self.expr(x, bindings, labels) for x in listed])
            cond = Binary("IN", self.expr(e.expr, bindings, labels), items, cross_kinds="error")
            return cond if op == "IN" else Unary("NOT", cond)
        return Binary(
            op,
            self.expr(e.expr, bindings, labels),
            self.expr(e.other, bindings, labels),
            cross_kinds="error",
        )

    def _equal_to(self, a: Any, b: Any, bindings, labels) -> CypherExpr:
        """``a = b``, as a RelationalExpression reads it."""
        relation = CompValue("RelationalExpression", expr=a, op="=", other=b)
        return self._relational(relation, bindings, labels)

    def _same_node(self, a: str, b: str, labels: dict[str, str]) -> CypherExpr:
        """Whether two subjects are the same: rows of one table with equal keys; two nodes read
        from the graph session with one graph identity."""
        if is_session_node(self._node(labels[a])) and is_session_node(self._node(labels[b])):
            return Binary("=", Property(Variable(a), GRAPH_ID), Property(Variable(b), GRAPH_ID))
        if labels[a] != labels[b]:
            return Literal(False, "boolean")
        nm = self._node(labels[a])
        by_column = {col: prop for prop, col in nm.properties.items()}
        out: CypherExpr | None = None
        for col in subject_key(nm):
            prop = by_column.get(col)
            if prop is None:
                raise SparqlRefused(f"{nm.table_name}'s key column {col} is not readable")
            eq = Binary("=", Property(Variable(a), prop), Property(Variable(b), prop))
            out = eq if out is None else Binary("AND", out, eq)
        assert out is not None
        return out

    def _same_term(self, a: str, b: str, labels: dict[str, str]) -> CypherExpr:
        """Whether the nodes ``a`` and ``b``, one term read in two graphs (_resolve_graphs), are
        one IRI: some IRI a session node of a named graph holds names both, each in its own graph
        (a blank node is no graph's but its own, so never)."""
        session = self.vocab.session
        graph_a, graph_b = self._graph_of.get(a), self._graph_of.get(b)
        if session is None:
            return Literal(False, "boolean")  # no session: no named graph holds anything
        named = graph_b if graph_b is not None else graph_a
        out: CypherExpr | None = None
        for iri, graph in sorted(session.nodes):
            if graph != named:
                continue
            ca = self._names_in(a, labels[a], iri, graph_a)
            cb = self._names_in(b, labels[b], iri, graph_b)
            if ca is None or cb is None:
                continue
            both = Binary("AND", ca, cb)
            out = both if out is None else Binary("OR", out, both)
        return out if out is not None else Literal(False, "boolean")

    def _names_in(self, var: str, label: str, iri: str, graph: str | None) -> CypherExpr | None:
        """That ``var`` (of ``label``) is the node ``iri`` names in ``graph`` (None: the default
        graph); None where it cannot be."""
        session = self.vocab.session
        assert session is not None
        if is_session_node(self._node(label)):
            held = session.nodes_of(iri, graph)
            if not held:
                return None
            return Binary("=", Property(Variable(var), GRAPH_ID), Literal(held[0], "string"))
        ref = parse_subject_iri(self.vocab.base, iri)
        if graph is not None or ref is None or not self._is_table(label, ref.domain, ref.table):
            return None  # a model row is the default graph's, named by an IRI of its table
        conds = self._key_conditions(var, label, iri)
        out = conds[0]
        for c in conds[1:]:
            out = Binary("AND", out, c)
        return out

    def _iri_match(self, var: str, iri: str, labels: dict[str, str]) -> CypherExpr:
        session = self.vocab.session
        if self._session_iri(iri):
            assert session is not None
            if labels[var] not in session.labels:
                return Literal(False, "boolean")
        else:
            ref = parse_subject_iri(self.vocab.base, iri)
            if ref is None or not self._is_table(labels[var], ref.domain, ref.table):
                return Literal(False, "boolean")
        conds = self._key_conditions(var, labels[var], iri)
        out = conds[0]
        for c in conds[1:]:
            out = Binary("AND", out, c)
        return out

    def _builtin(self, e: Any, bindings, labels) -> CypherExpr:
        name = e.name
        args = lambda *keys: [self.expr(getattr(e, k), bindings, labels) for k in keys]  # noqa: E731
        if name == "Builtin_BOUND":
            var = str(e.arg)
            if var in labels or isinstance(bindings.get(var, (None,))[0], IriConst):
                return Literal(True, "boolean")
            return IsNull(self.expr(e.arg, bindings, labels), negated=True)
        if name == "Builtin_REGEX":
            (text,) = args("text")
            return Binary("=~", text, self._regex_search(e.pattern, e.flags, bindings, labels))
        if name == "Builtin_CONTAINS":
            return Binary("CONTAINS", *args("arg1", "arg2"))
        if name == "Builtin_STRSTARTS":
            return Binary("STARTS WITH", *args("arg1", "arg2"))
        if name == "Builtin_STRENDS":
            return Binary("ENDS WITH", *args("arg1", "arg2"))
        if name == "Builtin_LCASE":
            return FunctionCall("toLower", args("arg"))
        if name == "Builtin_UCASE":
            return FunctionCall("toUpper", args("arg"))
        if name == "Builtin_STR":
            bound = bindings.get(str(e.arg), (None,))[0]
            if isinstance(bound, IriConst):
                return Literal(bound.iri, "string")
            return FunctionCall("toString", args("arg"))
        if name == "Builtin_ABS":
            return FunctionCall("abs", args("arg"))
        if name == "Builtin_COALESCE":
            return FunctionCall("coalesce", [self.expr(a, bindings, labels) for a in e.arg])
        if name == "Builtin_IF":
            cond, then, other = args("arg1", "arg2", "arg3")
            return Case(None, [(cond, then)], other)
        if name == "Builtin_sameTerm":
            settled = self._compare("=", e.arg1, e.arg2, bindings, labels)
            return settled if settled is not None else Binary("=", *args("arg1", "arg2"))
        if name in ("Builtin_isIRI", "Builtin_isURI", "Builtin_isLITERAL", "Builtin_isBLANK"):
            is_node = isinstance(e.arg, RdfVariable) and str(e.arg) in labels
            if name == "Builtin_isBLANK":
                return Literal(False, "boolean")
            wants_node = name != "Builtin_isLITERAL"
            if isinstance(e.arg, RdfVariable) and str(e.arg) not in labels:
                bound = bindings.get(str(e.arg))
                if bound is not None and isinstance(bound[0], IriConst):
                    is_node = True
            return Literal(is_node == wants_node, "boolean")
        scalar = self._scalar(e, bindings, labels)
        if scalar is not None:
            return scalar
        raise SparqlRefused(f"The SPARQL function {name.removeprefix('Builtin_')} is not supported")

    def _scalar(self, e: Any, bindings, labels) -> CypherExpr | None:
        """A string, numeric, date-part or cast function, or None where ``e`` is none of them."""
        name = e.name
        args = lambda *keys: [self.expr(getattr(e, k), bindings, labels) for k in keys]  # noqa: E731
        if name in _SHARED_SCALARS:
            return FunctionCall(
                _SHARED_SCALARS[name], args(*_SHARED_SCALAR_ARGS.get(name, ("arg",)))
            )
        if name in _HASHES:
            return FunctionCall(digests.HASH, [*args("arg"), Literal(_HASHES[name], "string")])
        if name == "Builtin_ENCODE_FOR_URI":
            return FunctionCall(digests.URI_ENCODE, args("arg"))
        if name == "Builtin_CONCAT":
            given = [] if e.arg == RDF_NIL else e.arg
            parts = [self.expr(a, bindings, labels) for a in given]
            return FunctionCall("strconcat", parts) if parts else Literal("", "string")
        if name == "Builtin_SUBSTR":
            # SPARQL counts from 1, the IR's substring from 0.
            text, start = args("arg", "start")
            rest = [self.expr(e.length, bindings, labels)] if e.length is not None else []
            return FunctionCall(
                "substring", [text, Binary("-", start, Literal(1, "number")), *rest]
            )
        if name == "Builtin_ROUND":
            # SPARQL rounds a half up, toward positive infinity; SQL's round away from zero.
            (x,) = args("arg")
            return FunctionCall("floor", [Binary("+", x, Literal(0.5, "number"))])
        if name == "Builtin_REPLACE":
            return self._replace(e, bindings, labels)
        if name == "Builtin_isNUMERIC":
            if self._kind(e.arg, bindings, labels) == _IRI:
                return Literal(False, "boolean")
            return Literal(self._datatype_of(e.arg, bindings) in _NUMERIC, "boolean")
        if name == "Function" and str(e.iri) == f"{XSD}integer":
            (given,) = e.expr
            return self._xsd_integer(given, self.expr(given, bindings, labels), bindings)
        if name == "Function" and str(e.iri) in _XSD_CAST_FNS:
            (x,) = [self.expr(a, bindings, labels) for a in e.expr]
            return FunctionCall(_XSD_CAST_FNS[str(e.iri)], [x])
        if name == "Function":
            raise SparqlRefused(f"The function <{e.iri}> is not supported")
        return None

    def _xsd_integer(self, given: Any, value: CypherExpr, bindings) -> CypherExpr:
        """xsd:integer(x) as XPath casts (SPARQL 1.1 17.1): a number toward zero; a string only
        in an integer's own lexical form, any other an error -- null, as a failed cast leaves a
        BIND unbound. Not Cypher's toInteger, which reads '2.9' as 2."""
        if self._is_numeric(given, bindings):
            return FunctionCall("toInteger", [value])
        lexical = Binary("=~", value, Literal(" *[+-]?[0-9]+ *", "string"))
        return Case(
            subject=None,
            whens=[(lexical, FunctionCall("toInteger", [copy.deepcopy(value)]))],
            default=Literal(None, "null"),
        )

    def _is_numeric(self, arg: Any, bindings) -> bool:
        """Whether ``arg`` is a number as far as the query says when it is read: a literal or a
        column of a numeric datatype, a cast to one, arithmetic, or a numeric function."""
        if isinstance(arg, RdfLiteral):
            return str(arg.datatype) in _NUMERIC
        if isinstance(arg, RdfVariable):
            return str(arg) in bindings and bindings[str(arg)][1] in _NUMERIC
        name = getattr(arg, "name", None)
        if name == "Function":
            return str(arg.iri) in _NUMERIC
        return name in (
            "AdditiveExpression",
            "MultiplicativeExpression",
            "UnaryMinus",
            "UnaryPlus",
            "Builtin_ABS",
            "Builtin_CEIL",
            "Builtin_FLOOR",
            "Builtin_ROUND",
            "Builtin_STRLEN",
        )

    @staticmethod
    def _divide(dividend: CypherExpr, divisor: CypherExpr, floating: bool) -> CypherExpr:
        """SPARQL's op:numeric-divide (SPARQL 1.1 17.4.1.4, XPath 3.1): an integer divided by an
        integer is a decimal, where Cypher's is an integer. Over xsd:float or xsd:double a zero
        divisor answers INF or NaN; over integers and decimals it is an error, which leaves a BIND
        unbound and a FILTER false, as null does (the TRY_CAST of a cast that fails is the same)."""
        quotient = Binary("/", FunctionCall("toFloat", [dividend]), divisor)
        if floating:
            return quotient
        return Case(
            subject=None,
            whens=[
                (Binary("=", copy.deepcopy(divisor), Literal(0, "number")), Literal(None, "null"))
            ],
            default=quotient,
        )

    def _is_floating(self, arg: Any, bindings) -> bool:
        """Whether ``arg`` is an xsd:float or xsd:double, as far as the query says when it is read:
        a literal or a column of that datatype, a cast to one, or arithmetic over one."""
        floating = (f"{XSD}double", f"{XSD}float")
        if isinstance(arg, RdfLiteral):
            return str(arg.datatype) in floating
        if isinstance(arg, RdfVariable):
            return str(arg) in bindings and bindings[str(arg)][1] in floating
        name = getattr(arg, "name", None)
        if name == "Function":
            return str(arg.iri) in floating
        if name in ("AdditiveExpression", "MultiplicativeExpression"):
            return any(self._is_floating(a, bindings) for a in [arg.expr, *(arg.other or [])])
        if name in ("UnaryMinus", "UnaryPlus"):
            return self._is_floating(arg.expr, bindings)
        return False

    def _datatype_of(self, arg: Any, bindings) -> str:
        """The datatype ``arg`` is known by when the query is read: a literal's own, or the
        column's of a variable bound to one."""
        if isinstance(arg, RdfLiteral):
            if arg.datatype is not None:
                return str(arg.datatype)
            return f"{XSD}string" if arg.language is None else f"{RDF}langString"
        if isinstance(arg, RdfVariable) and str(arg) in bindings:
            datatype = bindings[str(arg)][1]
            if datatype is not None:
                return datatype
        raise SparqlRefused("isNUMERIC takes a literal or a variable bound to a column")

    def _replace(self, e: Any, bindings, labels) -> CypherExpr:
        """REPLACE as a replacement of every match in the universal regex dialect (REQ-2142),
        written in each engine's flavour; its pattern and replacement are literals."""
        if not (isinstance(e.pattern, RdfLiteral) and isinstance(e.replacement, RdfLiteral)):
            raise SparqlRefused("REPLACE takes its pattern and replacement as literals")
        if e.flags is not None and not (
            isinstance(e.flags, RdfLiteral) and isinstance(e.flags.value, str)
        ):
            raise SparqlRefused("REPLACE flags are given as a string literal")
        given = str(e.flags) if e.flags is not None else ""
        if set(given) - set("qx"):
            raise SparqlRefused(
                f"REPLACE flags {''.join(sorted(set(given) - set('qx')))} are not supported; "
                "q and x are"
            )
        pattern = str(e.pattern)
        if "q" in given:
            pattern = re.escape(pattern)
        elif "x" in given:
            pattern = re.sub(r"(\\.)|\s", lambda m: m.group(1) or "", pattern)
        replacement = str(e.replacement)
        try:
            universal_regex.check(pattern, replacement)
        except universal_regex.NotUniversal as exc:
            raise SparqlRefused(f"REPLACE's {exc.field}: {exc}") from exc  # type: ignore[attr-defined]
        text = self.expr(e.arg, bindings, labels)
        # A text the pattern does not match is itself.
        return FunctionCall(
            UNIVERSAL_REGEX_REPLACE,
            [text, Literal(pattern, "string"), Literal(replacement, "string"), text],
        )

    def _regex_search(self, pattern: Any, flags: Any, bindings, labels) -> CypherExpr:
        """REGEX's pattern as a match of the whole text, which ``=~`` is: found anywhere in it,
        under its flags (XPath's: i, s and m inline; q the pattern taken as its text; x its
        whitespace dropped)."""
        if flags is not None and not (
            isinstance(flags, RdfLiteral) and isinstance(flags.value, str)
        ):
            raise SparqlRefused("REGEX flags are given as a string literal")
        given = str(flags) if flags is not None else ""
        unknown = set(given) - set("ismqx")
        if unknown:
            raise SparqlRefused(
                f"REGEX flags {''.join(sorted(unknown))} are not XPath's i, s, m, q, x"
            )
        inline = "".join(f for f in "ism" if f in given)
        literal = isinstance(pattern, RdfLiteral) and isinstance(pattern.value, str)
        if ("q" in given or "x" in given) and not literal:
            raise SparqlRefused("REGEX flags q and x take a pattern written as a literal")
        if literal:
            text = str(pattern)
            if "q" in given:
                text = re.escape(text)
            elif "x" in given:
                text = re.sub(r"(\\.)|\s", lambda m: m.group(1) or "", text)
            body: CypherExpr = Literal(text, "string")
        else:
            body = self.expr(pattern, bindings, labels)
        opened = f"(?s:.*)(?{inline}:" if inline else "(?s:.*)(?:"
        parts: list[CypherExpr] = [Literal(opened, "string"), body, Literal(")(?s:.*)", "string")]
        if all(isinstance(x, Literal) for x in parts):
            return Literal("".join(str(x.value) for x in parts if isinstance(x, Literal)), "string")
        return FunctionCall("concat", parts)

    # -- the statement --------------------------------------------------------------------

    def _aggregate(
        self, a: Any, bindings, labels, input_: tuple[CypherExpr, str | None] | None = None
    ) -> tuple[CypherExpr, str | None]:
        """One SPARQL aggregate as the IR's call, with the datatype of its result, reading
        ``input_`` (a value and its datatype) when given, else its own operand."""
        name = _AGGREGATE_NAMES.get(a.name)
        if name is None:
            raise SparqlRefused(
                f"The aggregate {a.name.removeprefix('Aggregate_')} is not supported"
            )
        distinct = a.get("distinct") == "DISTINCT"
        if str(a.vars) == "*":
            return FunctionCall("count", [], distinct=distinct, star=True), f"{XSD}integer"
        operand = a.vars
        var = str(operand) if isinstance(operand, RdfVariable) else None
        if input_ is not None:
            arg, datatype = input_
        elif var is not None and var in labels:
            if name not in ("count",):
                raise SparqlRefused(
                    f"?{var} is a subject; COUNT it, or aggregate one of its properties"
                )
            arg = self._key_of(var, labels)
            datatype = None
        else:
            arg = self.expr(operand, bindings, labels)
            datatype = bindings[var][1] if var is not None and var in bindings else None
        if name == "count":
            return FunctionCall("count", [arg], distinct=distinct), f"{XSD}integer"
        if name == "group_concat":
            separator = a.get("separator")
            sep = Literal(" " if separator is None else str(separator), "string")
            return FunctionCall("group_concat", [arg, sep], distinct=distinct), f"{XSD}string"
        if name == "avg":
            return FunctionCall("avg", [arg], distinct=distinct), (
                f"{XSD}double" if datatype in (f"{XSD}double", f"{XSD}float") else f"{XSD}decimal"
            )
        if name == "sum":
            kept = datatype if datatype in _NUMERIC else f"{XSD}decimal"
            return FunctionCall("sum", [arg], distinct=distinct), kept
        return FunctionCall(name, [arg], distinct=distinct), datatype

    def _key_of(self, var: str, labels: dict[str, str]) -> CypherExpr:
        """A subject's first key column, which tells one subject of its table from another."""
        nm = self._node(labels[var])
        by_column = {col: prop for prop, col in nm.properties.items()}
        column = subject_key(nm)[0]
        if column not in by_column:
            raise SparqlRefused(f"{nm.table_name}'s key column {column} is not readable")
        return Property(Variable(var), by_column[column])

    def _group_keys(self, keys: list[str], bindings, labels) -> list[CypherExpr]:
        out: list[CypherExpr] = []
        for key in keys:
            if key in labels:
                nm = self._node(labels[key])
                by_column = {col: prop for prop, col in nm.properties.items()}
                for column in subject_key(nm):
                    if column not in by_column:
                        raise SparqlRefused(
                            f"{nm.table_name}'s key column {column} is not readable"
                        )
                    out.append(Property(Variable(key), by_column[column]))
            elif key in bindings:
                out.append(bindings[key][0])
            else:
                raise SparqlRefused(f"GROUP BY ?{key}: the pattern binds no ?{key}")
        return out

    def _solution(
        self,
        group: _Group,
        labels: dict[str, str],
        reads: dict[int, Predicate],
        through_rows: bool,
    ) -> tuple[
        list[MatchStep | UnwindClause | ProcedureCall | WithClause],
        dict[str, tuple[CypherExpr, str | None]],
        dict[str, str],
    ]:
        """The steps of ``group`` under one interpretation, what each variable is bound to, and
        the labels with its OPTIONALs' nodes."""
        self._placed = set()
        self._graph_of = {}
        self._rows = 0
        self._opened = _opened_vars(group)
        labels = dict(labels)
        bindings: dict[str, tuple[CypherExpr, str | None]] = {}
        # A group's FILTER holds over its OPTIONALs' answers too, and a BIND may read what they
        # bind: both are read once the OPTIONALs are lowered, on the group's own MATCH.
        deferred = _Deferred() if group.optionals else None
        called, conditions = self._called(group, labels, bindings)
        unwinds: list[UnwindClause] = []
        steps: list[MatchStep | UnwindClause] = [
            self.lower_group(
                group,
                labels,
                bindings,
                optional=False,
                deferred=deferred,
                reads=reads,
                through_rows=through_rows,
                unwinds=unwinds,
            )
        ]
        labels = self._lower_optionals(group, labels, bindings, steps)
        steps.extend(unwinds)
        if deferred is not None:
            for var, expr in deferred.binds:
                bindings[var] = self._bound(var, expr, bindings, labels)
            for f in deferred.filters:
                conditions.append(self.expr(f, bindings, labels))
                _holds_somewhere(conditions[-1])
        conditions.extend(self._tested(group, labels, bindings))
        first = steps[0]
        assert isinstance(first, MatchStep)
        if first.where is not None:
            conditions.insert(0, first.where.expression)
        if conditions:
            cond = conditions[0]
            for c in conditions[1:]:
                cond = Binary("AND", cond, c)
            first.where = WhereClause(cond)
        return [*called, *steps], bindings, labels

    def _rebound(self, aggregation: "_Aggregation", bindings, labels) -> CypherExpr | None:
        """Bind the projection's rebindings over the aggregates in ``bindings``: its HAVING."""
        having: CypherExpr | None = None
        for var, expr in aggregation.rebinds:
            source = (
                aggregation.aggregates.get(str(expr)) if isinstance(expr, RdfVariable) else None
            )
            if source is not None and source.name == "Aggregate_Sample" and str(source.vars) == var:
                continue
            dt = (
                bindings[str(expr)][1]
                if isinstance(expr, RdfVariable) and str(expr) in bindings
                else None
            )
            bindings[var] = (self.expr(expr, bindings, labels), dt)
        for h in aggregation.having:
            c = self.expr(h, bindings, labels)
            having = c if having is None else Binary("AND", having, c)
        return having

    def _term(self, var: str, bindings, labels) -> CypherExpr:
        """``var`` as an RDF term of the answer."""
        if var in labels:
            return Term(Variable(var))
        bound = bindings.get(var)
        if bound is None:
            return Term(Literal(None, "null"))
        return Term(bound[0], datatype=bound[1])

    def _order_side(self, e: Any, bindings, labels) -> tuple[str, Any] | None:
        """What ORDER BY ``e`` sorts in this part: a node (by its variable here, which a BIND of it
        names too), an IRI, or a value of a kind (None where the query does not say). None where
        ``e`` is a variable this part leaves unbound."""
        if isinstance(e, RdfVariable):
            var = str(e)
            value, datatype = bindings.get(var, (None, None))
            if isinstance(value, Variable) and value.name in labels:
                var = value.name
            if var in labels:
                return _NODE, var
            if value is None:
                return None
            if isinstance(value, IriConst):
                return _IRI, value.iri
            return _VALUE, _kind_of(datatype)
        return _VALUE, _NUMBER if self._is_numeric(e, bindings) else None

    def _order_lanes(self, e: Any, bindings, labels) -> list[CypherExpr]:
        """An ORDER BY over values of several kinds as what every part can sort by, each part of
        another kind: its kind (unbound, then IRIs, then numbers and other literals, as SPARQL 1.1
        15.1 has it), its number and its text. A value of any kind may be unbound in a row: an
        OPTIONAL that matched nothing, an expression in error."""

        def kind(value: CypherExpr, bound_kind: int) -> CypherExpr:
            unbound = IsNull(copy.deepcopy(value), negated=False, implied=True)
            return Case(
                None, [(unbound, Literal(0, "number"))], default=Literal(bound_kind, "number")
            )

        no_number = FunctionCall("toFloat", [Literal(None, "null")])
        no_text = FunctionCall("toString", [Literal(None, "null")])
        side = self._order_side(e, bindings, labels)
        if side is None:
            return [Literal(0, "number"), no_number, no_text]
        if side[0] == _NODE:
            key = FunctionCall("toString", [self._key_of(side[1], labels)])
            return [kind(key, 1), no_number, key]
        if side[0] == _IRI:
            return [Literal(1, "number"), no_number, Literal(side[1], "string")]
        value = self.expr(e, bindings, labels)
        if side[1] == _NUMBER:
            return [kind(value, 2), FunctionCall("toFloat", [value]), no_text]
        return [kind(value, 3), no_number, FunctionCall("toString", [value])]

    def _order_value(self, e: Any, bindings, labels) -> CypherExpr:
        """What ORDER BY sorts on where every part's value is of one kind: a subject by its key,
        which is what its IRI differs by."""
        side = self._order_side(e, bindings, labels)
        if side is not None and side[0] == _NODE:
            return FunctionCall("toString", [self._key_of(side[1], labels)])
        return self.expr(e, bindings, labels)

    def statement(
        self,
        group: _Group,
        labels: dict[str, str],
        mods: dict,
        form: str,
        template,
        aggregation: "_Aggregation | None" = None,
        reads: dict[int, Predicate] | None = None,
        through_rows: bool = False,
    ) -> tuple[CypherAST, list[_PartOrder]]:
        """One UNION ALL part: ``group`` under one interpretation, its variable predicates standing
        for ``reads``, answered as ``form``; and what each ORDER BY condition sorts in it, which
        :func:`_put_order` gives it once every part's is known."""
        steps, bindings, labels = self._solution(group, labels, reads or {}, through_rows)

        group_keys: list[CypherExpr] | None = None
        having: CypherExpr | None = None
        if aggregation is not None:
            group_keys = self._group_keys(aggregation.keys, bindings, labels)
            for res, a in aggregation.aggregates.items():
                # A SAMPLE of a key is the key itself: the projection's way of naming it.
                if a.name == "Aggregate_Sample" and str(a.vars) in aggregation.keys:
                    key = str(a.vars)
                    bindings[res] = bindings[key] if key in bindings else (Variable(key), None)
                    continue
                bindings[res] = self._aggregate(a, bindings, labels)
            having = self._rebound(aggregation, bindings, labels)
            # A subject that is not a key is no value of the group.
            labels = {v: lab for v, lab in labels.items() if v in aggregation.keys}

        # A pipeline holds UNWINDs too, as the Cypher parser's does (an untyped list there).
        pipeline: list = list(steps)
        ast = CypherAST(pipeline=pipeline, return_clause=None, order_by=[], skip=None, limit=None)
        if form == "CONSTRUCT" and not _chooses_solutions(mods):
            ast.construct = [
                TripleTemplate(
                    *(  # type: ignore[arg-type]
                        self._template_term(x, lambda v: self._term(v, bindings, labels))
                        for x in triple
                    )
                )
                for triple in template
            ]
            return ast, []
        if form == "ASK":
            ast.return_clause = ReturnClause([ReturnItem(Literal(1, "number"), "ask", name="ask")])
            return ast, []
        answered = (
            [(f"{_TEMPLATE_PREFIX}{i}", v) for i, v in enumerate(_template_variables(template))]
            if form == "CONSTRUCT"
            else [(v, v) for v in mods["project"]]
        )
        items = [
            ReturnItem(self._term(v, bindings, labels), name, name=name) for name, v in answered
        ]
        ordered = [
            _PartOrder(
                self._order_side(c.expr, bindings, labels),
                self._order_value(c.expr, bindings, labels),
                self._order_lanes(c.expr, bindings, labels),
            )
            for c in mods.get("order", [])
        ]
        if not items and not ordered:
            # A CONSTRUCT whose template names no variable: one row per solution.
            items.append(ReturnItem(Literal(1, "number"), "one", name="one"))
        ast.return_clause = ReturnClause(
            items, distinct=bool(mods.get("distinct")), group_by=group_keys, having=having
        )
        return ast, ordered

    def aggregate_rows(
        self,
        spec: tuple[_Group, dict[str, str], dict[int, Predicate], bool],
        aggregation: "_Aggregation",
        inputs: dict[str, tuple[set[str | None], set[str | None]]],
        key_orders: dict[int, Any],
    ) -> CypherAST:
        """One part's rows of an aggregate over a variable predicate: each key as its term's text,
        which compares across parts as no JSON does on every engine, and each aggregate's input.
        ``inputs`` gains the kinds and datatypes each aggregate reads across the parts.
        ``key_orders`` are the ORDER BY conditions read of the keys, sorted by what each part's
        key is and not by that text."""
        group, part_labels, reads, through_rows = spec
        steps, bindings, labels = self._solution(group, part_labels, reads, through_rows)
        items = [
            ReturnItem(
                FunctionCall("toString", [self._term(key, bindings, labels)]),
                f"{_GROUP_PREFIX}{i}",
                name=f"{_GROUP_PREFIX}{i}",
            )
            for i, key in enumerate(aggregation.keys)
        ]
        for j, (res, a) in enumerate(aggregation.aggregates.items()):
            if str(a.vars) == "*" or (
                a.name == "Aggregate_Sample" and str(a.vars) in aggregation.keys
            ):
                continue
            kinds, datatypes = inputs.setdefault(res, (set(), set()))
            operand = a.vars
            var = str(operand) if isinstance(operand, RdfVariable) else None
            if a.name == "Aggregate_Count":
                term = (
                    self._term(var, bindings, labels)
                    if var is not None
                    else Term(self.expr(operand, bindings, labels))
                )
                value: CypherExpr = FunctionCall("toString", [term])
            else:
                side = self._side(operand, bindings, labels)
                value = Literal(None, "null")
                if side is not None and side[0] == _VALUE:
                    kinds.add(side[1] if var is not None else None)
                    datatypes.add(bindings[var][1] if var is not None else None)
                    value = self.expr(operand, bindings, labels)
                elif side is not None:
                    kinds.add(side[0])
                    if side[0] == _IRI:
                        value = Literal(side[1], "string")
            items.append(ReturnItem(value, f"{_INPUT_PREFIX}{j}", name=f"{_INPUT_PREFIX}{j}"))
        for i, expr in key_orders.items():
            for lane, value in zip(
                _ORDER_LANES, self._order_lanes(expr, bindings, labels), strict=True
            ):
                name = f"{_KEY_ORDER_PREFIX}{i}{lane}"
                items.append(ReturnItem(value, name, name=name))
        if not items:
            items.append(ReturnItem(Literal(1, "number"), "one", name="one"))
        pipeline: list = list(steps)  # UNWINDs too, as in statement()
        return CypherAST(
            pipeline=pipeline,
            return_clause=ReturnClause(items),
            order_by=[],
            skip=None,
            limit=None,
        )

    def aggregate_over(
        self,
        rows: CypherAST,
        aggregation: "_Aggregation",
        inputs: dict[str, tuple[set[str | None], set[str | None]]],
        mods: dict,
        key_orders: dict[int, Any],
    ) -> CypherAST:
        """The statement grouping the parts' rows ``rows`` (:meth:`aggregate_rows`). A key is its
        term's text, so only the answer reads one; ``key_orders`` sort by what the rows give."""
        keys = {key: Variable(f"{_GROUP_PREFIX}{i}") for i, key in enumerate(aggregation.keys)}
        names = aggregation.key_names()
        orders = [c.expr for c in mods.get("order", [])]
        reading = [
            *aggregation.having,
            *(e for _, e in aggregation.rebinds),
            *(e for i, e in enumerate(orders) if i not in key_orders),
        ]
        read = {v for e in reading if not isinstance(e, RdfVariable) for v in _expr_vars(e)}
        if read & names.keys():
            raise SparqlRefused(
                "A key grouped across the predicates of a variable predicate is of no one kind: "
                "an expression can't read it; project it, or name the predicate"
            )
        bindings: dict[str, tuple[CypherExpr, str | None]] = {}
        for j, (res, a) in enumerate(aggregation.aggregates.items()):
            if a.name == "Aggregate_Sample" and str(a.vars) in aggregation.keys:
                continue
            if str(a.vars) == "*":
                bindings[res] = self._aggregate(a, {}, {})
                continue
            column = Variable(f"{_INPUT_PREFIX}{j}")
            kinds, datatypes = inputs.get(res, (set(), set()))
            name = a.name.removeprefix("Aggregate_").upper()
            if len(kinds) > 1:
                raise SparqlRefused(
                    f"{name} reads values of several kinds across the predicates of a variable "
                    "predicate; FILTER them to one, or name the predicate"
                )
            if _NODE in kinds:
                raise SparqlRefused(
                    f"{name} reads subjects across the predicates of a variable predicate; "
                    "COUNT them, or aggregate one of their properties"
                )
            datatype = next(iter(datatypes)) if len(datatypes) == 1 else None
            bindings[res] = self._aggregate(a, {}, {}, input_=(column, datatype))
        having = self._rebound(aggregation, bindings, {})
        items = [
            ReturnItem(
                Term(keys[names[v]]) if v in names else self._term(v, bindings, {}),
                v,
                name=v,
            )
            for v in mods["project"]
        ]
        for i, expr in enumerate(orders):
            if i not in key_orders:
                items.append(
                    ReturnItem(self.expr(expr, bindings, {}), f"{_ORDER_PREFIX}{i}", name="")
                )
                continue
            # One value per group: the key settles it.
            items.extend(
                ReturnItem(
                    FunctionCall("min", [Variable(f"{_KEY_ORDER_PREFIX}{i}{lane}")]),
                    f"{_ORDER_PREFIX}{i}{lane}",
                    name="",
                )
                for lane in _ORDER_LANES
            )
        return CypherAST(
            pipeline=[],
            return_clause=ReturnClause(
                items,
                distinct=bool(mods.get("distinct")),
                group_by=list(keys.values()),
                having=having,
            ),
            order_by=[],
            skip=None,
            limit=None,
            parts=rows,
        )

    def construct_over(self, solutions: CypherAST, template: list[tuple[Any, Any, Any]]):
        """The CONSTRUCT whose solutions are the rows of ``solutions``, its ORDER BY, LIMIT and
        OFFSET applied (:meth:`statement`): SPARQL 1.1 (16.2) instantiates the template with the
        solutions its modifiers leave."""
        columns = {
            v: Variable(f"{_TEMPLATE_PREFIX}{i}")
            for i, v in enumerate(_template_variables(template))
        }
        return CypherAST(
            pipeline=[],
            return_clause=None,
            order_by=[],
            skip=None,
            limit=None,
            construct=[
                TripleTemplate(
                    *(  # type: ignore[arg-type]
                        self._template_term(x, lambda v: Term(columns[v])) for x in triple
                    )
                )
                for triple in template
            ],
            parts=solutions,
        )

    def _lower_optionals(
        self,
        group: _Group,
        labels: dict[str, str],
        bindings: dict[str, tuple[CypherExpr, str | None]],
        steps: list[MatchStep | UnwindClause],
    ) -> dict[str, str]:
        """``group``'s OPTIONALs, each an OPTIONAL MATCH after the steps it extends, and the
        OPTIONALs nested in each after it: an inner OPTIONAL extends its outer one's solutions
        (REQ-2135). Returns the labels with the OPTIONALs' nodes."""
        for opt in group.optionals:
            if any(
                _is_var(s)
                and str(s) in bindings
                and str(s) not in labels
                and not (_is_axiom(p, o) and _names_a_term(bindings[str(s)][0]))
                for s, p, o in opt.triples
            ):
                continue  # its subject is a value in this part: a literal has no triples
            opt_labels = self._optional_labels(opt, labels)
            if opt_labels is None:
                continue
            steps.append(self.lower_group(opt, {**labels, **opt_labels}, bindings, optional=True))
            labels = self._lower_optionals(opt, {**labels, **opt_labels}, bindings, steps)
        return labels

    def _template_term(self, x: Any, term) -> CypherExpr:
        if isinstance(x, RdfVariable):
            return term(str(x))
        if isinstance(x, URIRef):
            return Term(IriConst(str(x)))
        if isinstance(x, RdfLiteral):
            return Term(
                _literal(x), datatype=str(x.datatype) if x.datatype else None, lang=x.language
            )
        raise SparqlRefused("A blank node in a CONSTRUCT template is not supported")


def _literal(lit: Any) -> CypherExpr:
    """An RDF literal as the IR's value of it."""
    if lit.language is not None:
        return TypedLiteral(str(lit), None, lit.language)
    dt = str(lit.datatype) if lit.datatype is not None else None
    if dt is None or dt == f"{XSD}string":
        return Literal(str(lit), "string")
    if dt == f"{XSD}boolean":
        return Literal(bool(lit.toPython()), "boolean")
    return TypedLiteral(str(lit), dt)


def _typed(value: str, datatype: str | None) -> CypherExpr:
    """A key value from an IRI as the value its column holds."""
    if datatype is None or datatype == f"{XSD}string":
        return Literal(value, "string")
    return TypedLiteral(value, datatype)


def _describe_construct(algebra: Any) -> str:
    """The CONSTRUCT of a ``DESCRIBE <iri> ...``: each resource with every triple the model says
    of it, read through its class's predicates as ``<iri> ?p ?o`` reads them. A DESCRIBE over a
    pattern's variables is refused by name."""
    resources = [t for t in algebra.PV if isinstance(t, URIRef)]
    if len(resources) != len(algebra.PV):
        raise SparqlRefused("A DESCRIBE of a variable is not supported; DESCRIBE a resource's IRI")
    triples = [f"{r.n3()} ?p{i} ?o{i}" for i, r in enumerate(resources)]
    where = " UNION ".join(f"{{ {t} }}" for t in triples)
    return f"CONSTRUCT {{ {' . '.join(triples)} }} WHERE {{ {where} }}"


def _template_of(pattern: CompValue) -> list[tuple[Any, Any, Any]]:
    return [t for group in _alternatives(pattern, itertools.count()) for t in group.triples]


def compile_sparql(
    text: str, vocab: Vocabulary, lm: Any, commands: Commands | None = None
) -> CompiledSparql:
    """``text``, a SPARQL SELECT, ASK, CONSTRUCT or DESCRIBE of a resource, as the graph IR, read
    against ``vocab`` (built from the label map ``lm``); ``commands`` binds the commands its
    SERVICE clauses call (REQ-2402)."""
    try:
        parsed = parseQuery(text)
        # SELECT * names no projection: it is every variable in scope.
        written: Any = parsed[1]
        star = written.name == "SelectQuery" and not written.projection
        query = translateQuery(parsed, initNs=ARGUMENT_PREFIXES)
    except Exception as exc:  # rdflib raises pyparsing's and its own errors alike
        raise SparqlRefused(f"The query is not SPARQL this endpoint reads: {exc}") from exc
    algebra = query.algebra
    if algebra.name == "DescribeQuery":
        return compile_sparql(_describe_construct(algebra), vocab, lm)
    form = {"SelectQuery": "SELECT", "AskQuery": "ASK", "ConstructQuery": "CONSTRUCT"}.get(
        algebra.name
    )
    if form is None:
        raise SparqlRefused(f"A {algebra.name} is not supported; SELECT, ASK and CONSTRUCT are")
    if query.prologue is not None and getattr(algebra, "datasetClause", None):
        raise SparqlRefused("FROM and FROM NAMED are not supported")
    # REQ-2402: with no commands (an export's query) a SERVICE is refused as it is lowered.
    columns = put_calls(algebra, commands) if commands is not None else []
    return _compile_algebra(form, algebra, vocab, lm, columns if star else [])


def compile_where(
    where: CompValue,
    variables: list[str],
    vocab: Vocabulary,
    lm: Any,
    commands: Commands | None = None,
) -> CompiledSparql:
    """An update's WHERE pattern (REQ-2135, amended 2026-11-22) as the SELECT of ``variables``
    over it, lowered as any SELECT is: its solutions are what the update's templates are
    instantiated from."""
    projected = [RdfVariable(v) for v in variables]
    algebra = CompValue("SelectQuery", p=CompValue("Project", p=where, PV=projected), PV=projected)
    if commands is not None:
        put_calls(algebra, commands)
    return _compile_algebra("SELECT", algebra, vocab, lm)


def _template_variables(template: list[tuple[Any, Any, Any]]) -> list[str]:
    """A CONSTRUCT template's variables, each once, in the order written."""
    return list(dict.fromkeys(str(x) for triple in template for x in triple if _is_var(x)))


def _chooses_solutions(mods: dict) -> bool:
    """Whether the query orders its solutions or answers only some of them."""
    return bool(mods.get("order")) or any(mods.get(m) is not None for m in ("limit", "offset"))


def _put_order(parts: list[tuple[CypherAST, list[_PartOrder]]], several: set[int]) -> set[int]:
    """Give each part what the ORDER BY sorts it by, and return the conditions sorted by kind,
    number and text (:meth:`_Lowering._order_lanes`): ``several`` (those over a variable predicate)
    and each one whose values are IRIs or of several kinds across the parts (SPARQL 1.1, 15.1)."""
    lanes = set(several)
    for i in range(len(parts[0][1])):
        sides = [ordered[i].side for _, ordered in parts]
        kinds = {side[1] if side[0] == _VALUE else side[0] for side in sides if side is not None}
        if len(kinds) > 1 or _IRI in kinds:
            lanes.add(i)
    for ast, ordered in parts:
        for i, part in enumerate(ordered):
            assert ast.return_clause is not None  # only a part with an ORDER BY's columns has one
            name = f"{_ORDER_PREFIX}{i}"
            ast.return_clause.items.extend(
                [
                    ReturnItem(value, f"{name}{lane}", name="")
                    for lane, value in zip(_ORDER_LANES, part.lanes, strict=True)
                ]
                if i in lanes
                else [ReturnItem(part.value, name, name="")]
            )
    return lanes


def _left_out_optionals(group: _Group, vocab: Vocabulary, lm: Any, found: list[LeftOut]) -> _Group:
    """``group`` with each OPTIONAL reading an edge its reader cannot follow taken out: it matches
    nothing, so its variables are unbound (REQ-2426, amended 2026-12-20, EVERY RELATIONSHIP IS
    OPTIONAL, NO ATTRIBUTE). Such an edge is in no vocabulary of the reader, so a group that must
    match it has no interpretation and no solution already. Each is recorded in ``found``."""
    hidden = {
        edge_iri(vocab.base, n.rel_type): n
        for n in lm.unserved
        if edge_iri(vocab.base, n.rel_type) not in vocab.edges
    }
    if not hidden:
        return group

    def reads_hidden(g: _Group) -> bool:
        hit = False
        for _s, p, _o in g.triples:
            node = hidden.get(str(p))
            if node is not None:
                found.append(LeftOut(node.relationship_id, f"rel:{node.rel_type}", node.table_id))
                hit = True
        return hit

    def pruned(g: _Group) -> _Group:
        reads_hidden(g)
        g.optionals = [pruned(o) for o in g.optionals if not reads_hidden(o)]
        return g

    return pruned(group)


def _compile_algebra(
    form: str, algebra: CompValue, vocab: Vocabulary, lm: Any, columns: list[str] | None = None
) -> CompiledSparql:
    """The IR of a SELECT, ASK or CONSTRUCT ``algebra``, read against ``vocab``. ``columns``: the
    commands' columns a SELECT * answers beside the variables its patterns name."""
    pattern, mods = _solution_modifiers(algebra.p)
    pattern, aggregation = _aggregation(pattern)
    if aggregation is not None and form != "SELECT":
        raise SparqlRefused(f"GROUP BY and aggregates in a {form} are not supported")
    if form == "SELECT" and "project" not in mods:
        mods["project"] = [str(v) for v in algebra.PV]
    if columns:
        mods["project"] = list(dict.fromkeys([*mods["project"], *columns]))
    if form == "ASK":
        mods.pop("order", None)  # whether there is a solution is the same in any order
    template = None
    if form == "CONSTRUCT":
        # CONSTRUCT WHERE has no template of its own: its pattern is its template.
        template = list(algebra.template or _template_of(pattern))

    limit, allowed = union_allowance(
        mods.get("limit") is not None
        and not mods.get("order")
        and not mods.get("distinct")
        and aggregation is None
    )
    lowering = _Lowering(vocab, lm, limit, allowed)
    if form == "SELECT" and aggregation is None and vocab.session is None:
        _several_type_links(pattern, algebra, lowering, lm, itertools.count())
    specs = []
    combinations = 0
    alternatives = [
        _numbered(_resolve_graphs(g)) for g in _alternatives(pattern, itertools.count())
    ]
    # REQ-2426: an edge the reader cannot follow matches nothing (gql.left_out).
    left_out: list[LeftOut] = []
    alternatives = [_left_out_optionals(g, vocab, lm, left_out) for g in alternatives]
    for group in alternatives:
        for expanded in lowering.expand_axiom_joins(group):
            for labels in lowering.interpretations(expanded, {}):
                combinations += 1
                specs.extend(lowering.predicate_reads(expanded, labels, mods, aggregation))
    opened = {v for group in alternatives for v in _opened_vars(group)}
    orders = mods.get("order", [])
    lanes = {i for i, c in enumerate(orders) if _expr_vars(c.expr) & opened}
    over_parts = aggregation is not None and bool(opened)
    if aggregation is not None and not over_parts and len(specs) > 1:
        raise SparqlRefused(
            "An aggregate over subjects of several classes (or a UNION) is not supported yet; "
            "give the subjects one class"
        )
    key_orders: dict[int, Any] = {}
    if over_parts:
        assert aggregation is not None
        names, keys = aggregation.key_names(), set(aggregation.keys)
        for i, c in enumerate(orders):
            if isinstance(c.expr, RdfVariable) and str(c.expr) in names:
                key_orders[i] = RdfVariable(names[str(c.expr)])
            elif set() < _expr_vars(c.expr) <= keys:
                key_orders[i] = c.expr
    parts: list[tuple[CypherAST, list[_PartOrder]]] = []
    inputs: dict[str, tuple[set[str | None], set[str | None]]] = {}
    for spec in specs:
        try:
            if over_parts:
                assert aggregation is not None
                parts.append((lowering.aggregate_rows(spec, aggregation, inputs, key_orders), []))
            else:
                flat, part_labels, reads, through_rows = spec
                parts.append(
                    lowering.statement(
                        flat, part_labels, mods, form, template, aggregation, reads, through_rows
                    )
                )
        except _NoSolution:
            continue
    if combinations > allowed:
        raise SparqlRefused(
            union_refusal(
                f"The query matches {combinations} combinations of classes", limit, allowed
            )
            + "; give its subjects classes, or raise the limit (graph.union_limit)"
        )
    variables = mods.get("project", []) if form == "SELECT" else []
    if not parts:
        empty_row = None
        if aggregation is not None and not aggregation.keys:
            # One group of no solutions: its COUNTs are 0, a GROUP_CONCAT the empty string, and
            # every other aggregate unbound -- answered without running anything.
            empty_row = {}
            for var, expr in aggregation.rebinds:
                a = aggregation.aggregates.get(str(expr)) if isinstance(expr, RdfVariable) else None
                if a is not None and a.name == "Aggregate_Count":
                    empty_row[var] = {"literal": 0, "datatype": f"{XSD}integer"}
                elif a is not None and a.name == "Aggregate_GroupConcat":
                    empty_row[var] = {"literal": "", "datatype": f"{XSD}string"}
        return CompiledSparql(
            form,
            None,
            variables,
            empty=True,
            empty_row=empty_row,
            left_out=tuple(dict.fromkeys(left_out)),
        )
    lanes = set(key_orders) if over_parts else _put_order(parts, lanes)
    head = parts[0][0]
    head.union_parts = [(p, True) for p, _ in parts[1:]]
    if over_parts:
        assert aggregation is not None
        head = lowering.aggregate_over(head, aggregation, inputs, mods, key_orders)
    # SPARQL 1.1, 15.1: an unbound value sorts before every bound one, so last descending.
    head.order_by = [
        OrderItem(
            Variable(name),
            "DESC" if c.order == "DESC" else "ASC",
            nulls_first=c.order != "DESC",
        )
        for i, c in enumerate(orders)
        for name in (
            [f"{_ORDER_PREFIX}{i}{lane}" for lane in _ORDER_LANES]
            if i in lanes
            else [f"{_ORDER_PREFIX}{i}"]
        )
    ]
    head.skip = mods.get("offset")
    head.limit = 1 if form == "ASK" else mods.get("limit")
    head.modifiers_of_whole = True
    if form == "CONSTRUCT" and _chooses_solutions(mods):
        assert template is not None
        head = lowering.construct_over(head, template)
    return CompiledSparql(form, head, variables, left_out=tuple(dict.fromkeys(left_out)))
