# Copyright (c) 2026 Kenneth Stott
# Canary: 74133dbc-240e-4851-bc53-e99d2ab42768
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A graph read written as SPARQL (REQ-2136, REQ-2135): the graph IR of a statement printed as a
SPARQL SELECT over the role's vocabulary, exact or refused by name. Open as query uses it for a
GraphQL read, by way of the read's Cypher export.

The SELECT answers what the statement does when the SPARQL front end reads it back:

- A node is its variable, typed by its label's table class. A relationship is its edge type's
  predicate, written from its source to its target.
- A property a node holds is bound in an OPTIONAL of its own, inside the group that matches the
  node: a property with no value leaves its variable unbound, as a column holds null.
- An OPTIONAL MATCH is an OPTIONAL group, its WHERE that group's FILTER. A property its WHERE
  compares is bound in the group itself: a comparison holds of no null, so the group holds of the
  same rows either way.
- The statement's WHERE is the query's FILTER; DISTINCT, an aggregate (COUNT, MIN, MAX) and its
  grouping, ORDER BY, SKIP and LIMIT are the query's own.
- An inline property map on a node is the equality it means in a read, which the Cypher parser has
  already written into its match's WHERE (provisa.cypher.parser.with_inline_conditions).
- A whole node returned is its subject IRI; a relationship variable returned is its type's
  predicate IRI, BOUND beside its triple, inside the group that matches it (an OPTIONAL's own,
  unbound where it matched nothing). A relationship variable of several types is one branch per
  type, each the statement's patterns with that type's triple, joined by UNION; an OPTIONAL one
  adds the branch where no type matched (FILTER NOT EXISTS of each). One of no type is the same
  over each type the vocabulary has from its source's type to its target's, which are the types
  it matches; a conjunct ``NOT type(r) IN [...]`` of its WHERE drops the types it names from the
  branches. It is the statement's last step; after an OPTIONAL MATCH, its nodes are new or bound
  by the required patterns.
- A variable-length relationship with no variable, in a statement whose rows are DISTINCT, is a
  property path: its types an alternative, each walked as written (``^`` against its direction,
  both ways when undirected), repeated within its bounds -- ``min`` steps, then each step to
  ``max`` an optional one nested in the one before (``(S/(S)?)?``), so each level reaches each
  pair of ends once (REACH). Under DISTINCT the rows are the pairs of ends either way: a walk to a
  node within the bound has a shortest one, which repeats no relationship.
- ORDER BY is by the statement's own keys. Cypher sorts null after every value and SPARQL sorts an
  unbound one before (SPARQL 1.1, 15.1), so a key that can be unbound is sorted by BOUND first:
  ``DESC(BOUND(?x)) ASC(?x)``, ``ASC(BOUND(?x)) DESC(?x)``. A count is always bound.
- ``EXISTS { MATCH ... }``, a conjunct of a WHERE in a statement whose rows are DISTINCT, is its
  patterns and its WHERE in the group the WHERE filters, each node it alone names under a name
  of its own: under DISTINCT the rows it multiplies are one row, and a row it has no match for
  none, as the EXISTS keeps them. A variable-length relationship in it is a property path.
- An OR in an OPTIONAL MATCH's WHERE or an EXISTS's, whose properties are bound in the group
  itself, is exact when each of its alternatives reads the same properties: where one is null
  every alternative is, so the group holds of no row either way.

Anything else -- a nested list, a map, CASE, a function, arithmetic, a path variable, an
undirected fixed relationship, WITH, UNWIND, UNION, a parameter -- is refused, naming it.
"""

# Requirements: REQ-2136, REQ-2135

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field
from typing import TypeVar, cast

from provisa.gql.expr_ast import (
    Binary,
    CypherExpr,
    FunctionCall,
    IsNull,
    ListLiteral,
    Literal,
    Paren,
    Property,
    SubqueryExpr,
    Unary,
    Variable,
)
from provisa.gql.ir import CypherAST, MatchStep, NodePattern, PathPattern, RelPattern
from provisa.sparql_query.vocabulary import Vocabulary, edge_iri, table_class_iri


_T = TypeVar("_T")


class SparqlExportRefused(ValueError):
    """The statement has no exact SPARQL form; the message names what has none."""


_COMPARISONS = {"=": "=", "<>": "!=", "!=": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}
_STRING_TESTS = {"STARTS WITH": "STRSTARTS", "ENDS WITH": "STRENDS", "CONTAINS": "CONTAINS"}
_AGGREGATES = {"count": "COUNT", "min": "MIN", "max": "MAX"}
_NAME = re.compile(r"[^A-Za-z0-9_]")


def _var_name(text: str) -> str:
    name = _NAME.sub("_", text)
    return name if name and not name[0].isdigit() else f"v_{name}"


def _prefix_name(text: str) -> str:
    """``text`` as a PREFIX name, which starts with a letter (SPARQL's PN_PREFIX): a table named
    ``_terms`` is ``terms``."""
    name = _NAME.sub("_", text).lstrip("_")
    return name if name and name[0].isalpha() else f"n{name}"


def _string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped.replace(chr(13), "\\r")}"'


@dataclass
class _Group:
    """A group of the query: its triples, the OPTIONALs binding its nodes' properties, its
    FILTER and the OPTIONAL groups in it."""

    triples: list[str] = field(default_factory=list)
    properties: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    optionals: list["_Group"] = field(default_factory=list)
    #: ``BIND(... AS ?v)`` lines: a relationship variable's predicate.
    binds: list[str] = field(default_factory=list)
    #: Groups none of whose solutions may hold (``FILTER NOT EXISTS``).
    absent: list["_Group"] = field(default_factory=list)
    #: Groups joined as one UNION ahead of the rest: an OPTIONAL relationship's types.
    union: list["_Group"] = field(default_factory=list)

    def lines(self, indent: str) -> list[str]:
        out: list[str] = []
        for n, g in enumerate(self.union):
            out.append(f"{indent}{'UNION ' if n else ''}{{")
            out += g.lines(indent + "  ")
            out.append(f"{indent}}}")
        out += [f"{indent}{t}" for t in self.triples]
        out += [f"{indent}{b}" for b in self.binds]
        out += [f"{indent}OPTIONAL {{ {p} }}" for p in self.properties]
        for g in self.optionals:
            out.append(f"{indent}OPTIONAL {{")
            out += g.lines(indent + "  ")
            out.append(f"{indent}}}")
        for g in self.absent:
            out.append(f"{indent}FILTER NOT EXISTS {{")
            out += g.lines(indent + "  ")
            out.append(f"{indent}}}")
        out += [f"{indent}FILTER({f})" for f in self.filters]
        return out


class _Printer:
    def __init__(self, vocab: Vocabulary, lm) -> None:
        self.vocab = vocab
        self.lm = lm
        self.main = _Group()
        self.label: dict[str, str] = {}
        self.group: dict[str, _Group] = {}
        self.bound: dict[tuple[str, str], str] = {}
        self.names: set[str] = set()
        self.prefixes: dict[str, str] = {}
        #: The properties the statement returns: each is bound under the name it returns.
        self.wanted: set[tuple[str, str]] = set()
        #: Each relationship variable, by the SPARQL variable its predicate is bound to.
        self.rels: dict[str, str] = {}
        #: The statement's rows are DISTINCT: a variable-length relationship is a property path.
        self.distinct = False

    def snapshot(self) -> tuple:
        """The names and bindings so far, to print a branch from (:meth:`restore`)."""
        return (
            dict(self.label),
            dict(self.group),
            dict(self.bound),
            set(self.names),
            dict(self.rels),
        )

    def restore(self, snap: tuple) -> None:
        label, group, bound, names, rels = snap
        self.label, self.group, self.bound = dict(label), dict(group), dict(bound)
        self.names, self.rels = set(names), dict(rels)

    def prefix(self, wanted: str, ns: str) -> None:
        """A PREFIX for ``ns``, named ``wanted`` unless that name is another's."""
        if ns in self.prefixes.values():
            return
        stem = _prefix_name(wanted)
        name, n = stem, 1
        while name in self.prefixes:
            n += 1
            name = f"{stem}{n}"
        self.prefixes[name] = ns

    # -- names --

    def _fresh(self, wanted: str) -> str:
        name, n = _var_name(wanted), 1
        while name in self.names:
            n += 1
            name = f"{_var_name(wanted)}_{n}"
        self.names.add(name)
        return name

    def _iri(self, iri: str) -> str:
        for prefix, ns in self.prefixes.items():
            local = iri[len(ns) :]
            if iri.startswith(ns) and local and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", local):
                return f"{prefix}:{local}"
        return f"<{iri}>"

    def _node_of(self, label: str):
        nm = self.lm.nodes.get(label)
        classes = self.vocab.classes_of.get(label)
        if nm is None or not classes:
            raise SparqlExportRefused(f"The label {label} has no class in the SPARQL vocabulary")
        return nm, classes[0]

    def _type_of(self, var: str, labels: list[str]) -> str:
        """The node type ``labels`` name: a table label naming one type, or a domain and a table
        label (``Ontology:Terms``, as the graph schema names a node) naming one type of the two.
        A label is the served one (``nodes_by_table``), never the type name the label map and the
        vocabulary key a type by: that name follows the deployment's naming (``domain_prefix``)."""
        if len(labels) == 1:
            types = self.lm.nodes_by_table.get(labels[0], [])
            if len(types) == 1:
                return types[0]
        if len(labels) == 2:
            for domain, table in (labels, labels[::-1]):
                if domain in self.lm.domains:
                    types = self.lm.domain_table_types(domain, table)
                    if len(types) == 1:
                        return types.pop()
        raise SparqlExportRefused(
            f"The node {var}'s labels {':'.join(labels)} name no one node type"
        )

    # -- patterns --

    def node(self, n: NodePattern, group: _Group) -> str:
        # An inline property map is already its match's WHERE (with_inline_conditions).
        if n.variable is None:
            raise SparqlExportRefused("A node with no variable has no SPARQL form here")
        var = n.variable
        if var in self.label:
            if n.labels and self._type_of(var, n.labels) != self.label[var]:
                raise SparqlExportRefused(f"The node {var} is matched with another label")
            return var
        label = self._type_of(var, n.labels)
        nm, cls = self._node_of(label)
        self.prefix(nm.domain_id, self.vocab.prefixes[nm.domain_id])
        self.label[var] = label
        self.group[var] = group
        self.names.add(_var_name(var))
        group.triples.append(f"?{_var_name(var)} a {self._iri(cls)} .")
        return var

    def _predicate(self, rel_type: str, src: str, dst: str) -> str:
        """The predicate of ``rel_type`` from node ``src`` to node ``dst``."""
        iri = edge_iri(self.vocab.base, rel_type)
        ends = (self.label[src], self.label[dst])
        if not any((e.source, e.target) == ends for e in self.vocab.edges.get(iri, [])):
            raise SparqlExportRefused(
                f"The relationship {rel_type} from {ends[0]} to {ends[1]} has no SPARQL predicate"
            )
        return self._iri(iri)

    def edge(self, left: str, rel: RelPattern, right: str, group: _Group) -> None:
        if rel.path is not None:
            raise SparqlExportRefused("A path or a variable-length relationship")
        if rel.properties or rel.property_text:
            raise SparqlExportRefused("An inline property map on a relationship")
        if rel.variable_length or rel.min_hops is not None or rel.max_hops is not None:
            self.walk(left, rel, right, group)
            return
        if len(rel.types) != 1:
            raise SparqlExportRefused(
                "A relationship of no type or of several types, other than a variable in the "
                "statement's last step"
            )
        if rel.direction == "none":
            raise SparqlExportRefused("An undirected relationship")
        src, dst = (left, right) if rel.direction == "right" else (right, left)
        predicate = self._predicate(rel.types[0], src, dst)
        group.triples.append(f"?{_var_name(src)} {predicate} ?{_var_name(dst)} .")
        if rel.variable is not None:
            # A relationship returned is its type's predicate.
            if rel.variable in self.label or rel.variable in self.rels:
                raise SparqlExportRefused(f"The relationship {rel.variable} is matched twice")
            name = self._fresh(rel.variable)
            self.rels[rel.variable] = name
            group.binds.append(f"BIND({predicate} AS ?{name})")

    def walk(self, left: str, rel: RelPattern, right: str, group: _Group) -> None:
        """A variable-length relationship as a property path (the module's rule)."""
        if rel.variable is not None:
            raise SparqlExportRefused("A variable-length relationship variable")
        if not rel.types:
            raise SparqlExportRefused("A variable-length relationship of no type")
        if not self.distinct:
            raise SparqlExportRefused(
                "A variable-length relationship in a statement whose rows are not DISTINCT"
            )
        low = 1 if rel.min_hops is None else rel.min_hops
        high = rel.max_hops
        if high is not None and (high < low or high == 0):
            raise SparqlExportRefused(f"A walk of {low} to {high} relationships")
        ways: list[str] = []
        for rel_type in rel.types:
            iri = edge_iri(self.vocab.base, rel_type)
            if not self.vocab.edges.get(iri):
                raise SparqlExportRefused(f"The relationship {rel_type} has no SPARQL predicate")
            predicate = self._iri(iri)
            if rel.direction in ("right", "none"):
                ways.append(predicate)
            if rel.direction in ("left", "none"):
                ways.append(f"^{predicate}")
        step = f"({'|'.join(ways)})"
        if high is None:
            # Unbounded: as far as the walk goes, past ``low - 1`` steps.
            parts = [step] * max(low - 1, 0) + [f"{step}{'*' if low == 0 else '+'}"]
        else:
            parts = [step] * low
            if high > low:
                nested = f"{step}?"
                for _ in range(high - low - 1):
                    nested = f"({step}/{nested})?"
                parts.append(nested)
        group.triples.append(f"?{_var_name(left)} {'/'.join(parts)} ?{_var_name(right)} .")

    def pattern(self, p, group: _Group) -> None:
        if not isinstance(p, PathPattern):
            raise SparqlExportRefused("A path function or a triple pattern")
        vars_ = [self.node(n, group) for n in p.nodes]
        for i, rel in enumerate(p.rels):
            self.edge(vars_[i], rel, vars_[i + 1], group)

    # -- values --

    def prop(self, var: str, name: str, required_in: _Group | None = None) -> str:
        """The variable bound to ``var``'s property ``name``. ``required_in``: bound in that
        group itself (a property its OPTIONAL's WHERE compares), not in an OPTIONAL of its own."""
        if var not in self.label:
            raise SparqlExportRefused(f"The variable {var} is no node of the pattern")
        key = (var, name)
        if key in self.bound:
            return self.bound[key]
        nm = self.lm.nodes[self.label[var]]
        if name not in nm.properties:
            raise SparqlExportRefused(f"{self.label[var]} has no property {name}")
        # REQ-2163: a term-bound column is written under its term's property, any other under
        # its column's own.
        iri = self.vocab.property_iri(self.label[var], name)
        if iri is None:
            raise SparqlExportRefused(
                f"{self.label[var]}'s property {name} has no SPARQL predicate"
            )
        own = f"{table_class_iri(self.vocab.base, nm.domain_id, nm.model_name)}#"
        if iri.startswith(own):
            self.prefix(nm.model_name, own)
        else:
            self.prefix("term", self.vocab.prefixes["term"])
        v = self._fresh(name if (var, name) in self.wanted else f"{var}_{name}")
        triple = f"?{_var_name(var)} {self._iri(iri)} ?{v}"
        if required_in is not None:
            required_in.triples.append(f"{triple} .")
        else:
            self.group[var].properties.append(triple)
        self.bound[key] = v
        return v

    def expr(self, e: CypherExpr, required_in: _Group | None = None) -> str:
        if isinstance(e, Paren):
            return f"({self.expr(e.inner, required_in)})"
        if isinstance(e, Property) and isinstance(e.obj, Variable):
            return f"?{self.prop(e.obj.name, e.name, required_in)}"
        if isinstance(e, Literal):
            return self.literal(e)
        if isinstance(e, Unary) and e.op.upper() == "NOT":
            return f"!({self.expr(e.operand, required_in)})"
        if isinstance(e, Unary) and e.op == "-" and isinstance(e.operand, Literal):
            return f"-{self.literal(e.operand)}"
        if isinstance(e, IsNull) and isinstance(e.operand, Property):
            if required_in is not None:
                raise SparqlExportRefused("IS NULL in an OPTIONAL MATCH's WHERE")
            bound = f"BOUND({self.expr(e.operand)})"
            return bound if e.negated else f"!{bound}"
        if isinstance(e, Binary):
            op = e.op.upper()
            if op in ("AND", "OR"):
                if op == "OR" and required_in is not None and not _same_properties(e):
                    raise SparqlExportRefused("OR in an OPTIONAL MATCH's WHERE")
                joint = " && " if op == "AND" else " || "
                return f"({self.expr(e.left, required_in)}{joint}{self.expr(e.right, required_in)})"
            if op in _COMPARISONS:
                left, right = self.expr(e.left, required_in), self.expr(e.right, required_in)
                return f"{left} {_COMPARISONS[op]} {right}"
            if op == "IN" and isinstance(e.right, ListLiteral):
                items = ", ".join(self.literal(i) for i in e.right.items)
                return f"{self.expr(e.left, required_in)} IN ({items})"
            if op in _STRING_TESTS and isinstance(e.right, Literal) and e.right.kind == "string":
                return (
                    f"{_STRING_TESTS[op]}({self.expr(e.left, required_in)}, "
                    f"{self.literal(e.right)})"
                )
            raise SparqlExportRefused(f"The operator {e.op} has no exact SPARQL form")
        if isinstance(e, FunctionCall):
            raise SparqlExportRefused(f"The function {e.name}() has no exact SPARQL form")
        if isinstance(e, SubqueryExpr):
            raise SparqlExportRefused(f"{e.kind} {{ }} other than an EXISTS conjunct of a WHERE")
        raise SparqlExportRefused(f"{type(e).__name__} has no SPARQL form here")

    def where(self, e: CypherExpr, group: _Group, required_in: _Group | None = None) -> None:
        """The WHERE ``e`` filtering ``group``: each EXISTS conjunct its patterns in the group
        (:meth:`exists`), the rest its FILTER."""
        conjuncts = _and_conjuncts(e)
        if not any(isinstance(c, SubqueryExpr) for c in conjuncts):
            group.filters.append(self.expr(e, required_in))
            return
        rest: list[CypherExpr] = []
        for conjunct in conjuncts:
            if isinstance(conjunct, SubqueryExpr) and conjunct.kind == "EXISTS":
                self.exists(conjunct.body, group, required_in)
            else:
                rest.append(conjunct)
        if rest:
            joint = rest[0]
            for more in rest[1:]:
                joint = Binary("AND", joint, more)
            group.filters.append(self.expr(joint, required_in))

    def exists(self, body: CypherAST, group: _Group, required_in: _Group | None) -> None:
        """``EXISTS { MATCH ... }`` as its patterns and WHERE in ``group``: exact under DISTINCT,
        where the rows it multiplies are one row. Each node only it names is matched under a name
        of its own, so no other part of the statement is joined to it."""
        if not self.distinct:
            raise SparqlExportRefused("An EXISTS in a statement whose rows are not DISTINCT")
        if body.union_parts or body.call_subqueries or body.order_by:
            raise SparqlExportRefused("An EXISTS of more than its patterns and their WHERE")
        if body.skip is not None or body.limit is not None:
            raise SparqlExportRefused("An EXISTS of more than its patterns and their WHERE")
        if len(body.pipeline) != 1 or not isinstance(body.pipeline[0], MatchStep):
            raise SparqlExportRefused("An EXISTS of more than one MATCH")
        step = body.pipeline[0]
        if any(m.optional or m.variable is not None for m in step.matches):
            raise SparqlExportRefused("An OPTIONAL MATCH or a path variable in an EXISTS")
        own = {
            n.variable
            for m in step.matches
            if isinstance(m.pattern, PathPattern)
            for n in m.pattern.nodes
            if n.variable is not None and n.variable not in self.label
        }
        renamed = {v: self._fresh(v) for v in sorted(own)}
        step = _renamed(step, renamed)
        for m in step.matches:
            self.pattern(m.pattern, group)
        if step.where is not None:
            self.where(step.where.expression, group, required_in)

    def literal(self, e: CypherExpr) -> str:
        if not isinstance(e, Literal):
            raise SparqlExportRefused(f"{type(e).__name__} where a literal is written")
        if e.kind == "string":
            return _string(str(e.value))
        if e.kind == "boolean" or isinstance(e.value, bool):
            return "true" if e.value else "false"
        if e.kind == "number" and isinstance(e.value, (int, float)):
            return repr(e.value)
        raise SparqlExportRefused(f"The literal {e.value!r} has no SPARQL form here")


def _and_conjuncts(e: CypherExpr) -> list[CypherExpr]:
    """``e``'s top-level AND operands, each in turn."""
    if isinstance(e, Paren):
        return _and_conjuncts(e.inner)
    if isinstance(e, Binary) and e.op.upper() == "AND":
        return _and_conjuncts(e.left) + _and_conjuncts(e.right)
    return [e]


def _renamed(e: _T, names: dict[str, str]) -> _T:
    """A copy of ``e`` (an IR tree) with each node variable ``names`` holds named its new name."""
    if not names:
        return e
    if isinstance(e, list):
        return cast(_T, [_renamed(x, names) for x in e])
    if isinstance(e, tuple):
        return cast(_T, tuple(_renamed(x, names) for x in e))
    if isinstance(e, dict):
        return cast(_T, {k: _renamed(v, names) for k, v in e.items()})
    if not dataclasses.is_dataclass(e) or isinstance(e, type):
        return e
    changes = {f.name: _renamed(getattr(e, f.name), names) for f in dataclasses.fields(e)}
    if isinstance(e, NodePattern) and e.variable in names:
        changes["variable"] = names[e.variable]
    elif isinstance(e, Variable) and e.name in names:
        changes["name"] = names[e.name]
    return dataclasses.replace(e, **changes)


def _properties_read(
    e: object,  # object-ok: walks any IR value (dataclass, list, scalar)
) -> set[tuple[str, str]]:
    """The node properties ``e`` reads, each (variable, name)."""
    if isinstance(e, Property) and isinstance(e.obj, Variable):
        return {(e.obj.name, e.name)}
    if isinstance(e, (list, tuple)):
        return set().union(*(_properties_read(x) for x in e))
    if dataclasses.is_dataclass(e) and not isinstance(e, type):
        return set().union(*(_properties_read(getattr(e, f.name)) for f in dataclasses.fields(e)))
    return set()


def _same_properties(e: Binary) -> bool:
    """Whether every alternative of the OR ``e`` reads the same properties, at least one: where
    one is null each alternative is, so binding them in its group keeps the rows it keeps."""

    def alternatives(x: CypherExpr) -> list[CypherExpr]:
        if isinstance(x, Paren):
            return alternatives(x.inner)
        if isinstance(x, Binary) and x.op.upper() == "OR":
            return alternatives(x.left) + alternatives(x.right)
        return [x]

    read = [_properties_read(a) for a in alternatives(e)]
    return bool(read[0]) and all(r == read[0] for r in read)


def _holds_map(e: object) -> bool:  # object-ok: walks any IR value (dataclass, list, scalar)
    """Whether ``e`` builds a map anywhere in it (a nested GraphQL object)."""
    if type(e).__name__ in ("MapLiteral", "MapProjection"):
        return True
    if isinstance(e, (list, tuple)):
        return any(_holds_map(x) for x in e)
    if dataclasses.is_dataclass(e) and not isinstance(e, type):
        return any(_holds_map(getattr(e, f.name)) for f in dataclasses.fields(e))
    return False


def _branched_rel(step: MatchStep) -> RelPattern | None:
    """The relationship variable of ``step`` the query branches on, if one is: one of several
    types, or of no type (each type the vocabulary has between its ends). One of one type is its
    predicate, BOUND inside the group that matches it -- an OPTIONAL's own, where no match leaves
    it unbound, as Cypher's null (REQ-2136)."""
    found = [
        rel
        for m in step.matches
        if isinstance(m.pattern, PathPattern)
        for rel in m.pattern.rels
        if rel.variable is not None
        and len(rel.types) != 1
        and rel.path is None
        and not rel.variable_length
        and rel.min_hops is None
        and rel.max_hops is None
    ]
    if not found:
        return None
    if len(found) > 1 or len(step.matches) > 1:
        raise SparqlExportRefused("A step with a relationship variable and more patterns")
    return found[0]


@dataclass
class _Branches:
    """The groups the query's branches add to its required patterns, one per type; ``own`` the
    variables only the branches bind. For an OPTIONAL MATCH there are none: ``optional`` is its one
    OPTIONAL group, holding a UNION of a branch per type."""

    groups: list[_Group]
    own: set[str]
    optional: _Group | None = None


def _types_left_out(e: CypherExpr, rel_var: str) -> list[str] | None:
    """The types ``NOT type(rel_var) IN [...]`` leaves out, when ``e`` is that conjunct."""
    while isinstance(e, Paren):
        e = e.inner
    if not (isinstance(e, Unary) and e.op.upper() == "NOT"):
        return None
    test = e.operand
    while isinstance(test, Paren):
        test = test.inner
    if not (
        isinstance(test, Binary)
        and test.op.upper() == "IN"
        and isinstance(test.left, FunctionCall)
        and test.left.name.lower() == "type"
        and len(test.left.args) == 1
        and isinstance(test.left.args[0], Variable)
        and test.left.args[0].name == rel_var
        and isinstance(test.right, ListLiteral)
    ):
        return None
    types: list[str] = []
    for item in test.right.items:
        if not (isinstance(item, Literal) and item.kind == "string"):
            raise SparqlExportRefused(f"type({rel_var}) IN a list of anything but type names")
        types.append(str(item.value))
    return types


def _branch_types(
    p: _Printer, pattern: PathPattern, rel: RelPattern, where: CypherExpr | None
) -> tuple[list[str], CypherExpr | None]:
    """The types the query branches on for ``rel`` and the rest of the step's WHERE: its own
    types, or, when it names none, each the vocabulary has from its source's type to its
    target's (the types a relationship of no type matches between them); less those a conjunct
    ``NOT type(r) IN [...]`` of the WHERE leaves out, which is no part of the rest."""
    assert rel.variable is not None  # _branched_rel branches on a relationship variable alone
    left_out: set[str] = set()
    rest: list[CypherExpr] = []
    for conjunct in _and_conjuncts(where) if where is not None else []:
        types = _types_left_out(conjunct, rel.variable)
        if types is None:
            rest.append(conjunct)
        else:
            left_out.update(types)
    if rel.types:
        candidates = list(rel.types)
    else:
        if rel.direction == "none":
            raise SparqlExportRefused("An undirected relationship")
        at = next(i for i, r in enumerate(pattern.rels) if r is rel)
        ends = []
        for n in (pattern.nodes[at], pattern.nodes[at + 1]):
            if n.variable is not None and n.variable in p.label:
                ends.append(p.label[n.variable])
            elif n.labels:
                ends.append(p._type_of(n.variable or "", n.labels))
            else:
                raise SparqlExportRefused(
                    f"A relationship of no type to a node of no label ({rel.variable})"
                )
        src, dst = ends if rel.direction == "right" else ends[::-1]
        candidates = sorted(
            {ep.rel_type for _iri, ep in p.vocab.edges_of.get(src, []) if ep.target == dst}
        )
    types = [t for t in candidates if t not in left_out]
    if not types:
        raise SparqlExportRefused(
            f"The relationship {rel.variable} has no type the SPARQL vocabulary holds"
        )
    if not rest:
        return types, None
    joint = rest[0]
    for more in rest[1:]:
        joint = Binary("AND", joint, more)
    return types, joint


def _branches(p: _Printer, step: MatchStep, rel: RelPattern) -> _Branches:
    optional = step.matches[0].optional
    pattern = step.matches[0].pattern
    assert isinstance(pattern, PathPattern)  # _branched_rel found the relationship in one
    types, where = _branch_types(p, pattern, rel, step.where.expression if step.where else None)
    before = p.snapshot()
    groups: list[_Group] = []
    for rel_type in types:
        p.restore(before)
        group = _Group()
        one = dataclasses.replace(rel, types=[rel_type])
        p.pattern(
            dataclasses.replace(pattern, rels=[one if r is rel else r for r in pattern.rels]),
            group,
        )
        if where is not None and not optional:
            p.where(where, group, required_in=group)
        groups.append(group)
    if not optional:
        return _Branches(groups, set(p.label) - set(before[0]))
    # One OPTIONAL holding a UNION of a branch per type, its WHERE the OPTIONAL's own: the
    # statement is written once, and where no type matched the OPTIONAL binds nothing.
    held = _Group(union=groups)
    if where is not None:
        p.where(where, held, required_in=held)
    return _Branches([], set(p.label) - set(before[0]), held)


def ir_to_sparql(ast: CypherAST, vocab: Vocabulary, lm) -> str:
    """``ast`` as a SPARQL SELECT over ``vocab``, or :class:`SparqlExportRefused`."""
    if ast.union_parts:
        raise SparqlExportRefused("UNION")
    if ast.call_subqueries:
        raise SparqlExportRefused("A CALL subquery (a nested list)")
    if ast.construct is not None or ast.return_clause is None:
        raise SparqlExportRefused("A statement with no RETURN")
    p = _Printer(vocab, lm)
    p.prefix("rel", vocab.prefixes["rel"])
    ret = ast.return_clause
    if ret.group_by is not None or ret.having is not None:
        raise SparqlExportRefused("GROUP BY or HAVING")
    # A returned property is bound under the name the statement returns it by.
    p.wanted = {
        (i.expression.obj.name, i.expression.name)
        for i in ret.items
        if isinstance(i.expression, Property) and isinstance(i.expression.obj, Variable)
    }

    p.distinct = ret.distinct
    seen_optional = False
    required_where: list[CypherExpr] = []
    #: The statement's last step, when it holds a relationship variable of several types or of
    #: none: a branch of the query per type (the module's rule).
    branched: tuple[MatchStep, RelPattern] | None = None
    for i, step in enumerate(ast.pipeline):
        if not isinstance(step, MatchStep):
            raise SparqlExportRefused(f"{type(step).__name__.removesuffix('Clause').upper()}")
        optional = bool(step.matches) and all(m.optional for m in step.matches)
        if not optional and any(m.optional for m in step.matches):
            raise SparqlExportRefused("A MATCH and an OPTIONAL MATCH in one step")
        for m in step.matches:
            if m.variable is not None:
                raise SparqlExportRefused("A path variable")
        several = _branched_rel(step)
        if several is not None:
            if i != len(ast.pipeline) - 1:
                raise SparqlExportRefused(
                    "A relationship variable branched on before the statement's last step"
                )
            # After an OPTIONAL MATCH a branch repeats the groups before it, OPTIONALs and all:
            # exact while it joins them by what the required patterns bind alone.
            if seen_optional and any(
                var in p.group and p.group[var] is not p.main
                for m in step.matches
                if isinstance(m.pattern, PathPattern)
                for var in (n.variable for n in m.pattern.nodes)
            ):
                raise SparqlExportRefused(
                    "A relationship variable branched on from a node an earlier OPTIONAL MATCH "
                    "binds"
                )
            branched = (step, several)
            break
        if optional:
            seen_optional = True
            # An OPTIONAL group joins what is outside it only by variables bound there: a node
            # another OPTIONAL binds, unbound where that one matched nothing, would join any.
            if any(
                var in p.group and p.group[var] is not p.main
                for m in step.matches
                if isinstance(m.pattern, PathPattern)
                for var in (n.variable for n in m.pattern.nodes)
            ):
                raise SparqlExportRefused(
                    "An OPTIONAL MATCH from a node an earlier OPTIONAL MATCH binds"
                )
            group = _Group()
            for m in step.matches:
                p.pattern(m.pattern, group)
            if step.where is not None:
                p.where(step.where.expression, group, required_in=group)
            p.main.optionals.append(group)
        else:
            if seen_optional and step.matches:
                raise SparqlExportRefused("A MATCH after an OPTIONAL MATCH")
            for m in step.matches:
                p.pattern(m.pattern, p.main)
            if step.where is not None:
                required_where.append(step.where.expression)
    for w in required_where:
        p.where(w, p.main)
    branches = _branches(p, *branched) if branched is not None else None
    if branches is not None and branches.optional is not None:
        p.main.optionals.append(branches.optional)

    select: list[str] = []
    keys: list[str] = []
    aggregated = False
    counts: set[str] = set()  # the names counts are returned as
    for item in ret.items:
        e = item.expression
        if isinstance(e, FunctionCall) and e.name.lower() in _AGGREGATES:
            aggregated = True
            fn = _AGGREGATES[e.name.lower()]
            if e.star:
                arg = "*"
            elif len(e.args) == 1 and isinstance(e.args[0], Property):
                arg = p.expr(e.args[0])
            elif len(e.args) == 1 and isinstance(e.args[0], Variable) and fn == "COUNT":
                arg = f"?{_var_name(p.node(NodePattern(e.args[0].name, [], {}), p.main))}"
            else:
                raise SparqlExportRefused(f"{e.name}() of anything but a property or a node")
            distinct = "DISTINCT " if e.distinct else ""
            name = p._fresh(item.alias or e.name.lower())
            select.append(f"({fn}({distinct}{arg}) AS ?{name})")
            p.bound[("", item.alias or "")] = name
            if fn == "COUNT":
                counts.add(f"?{name}")
        elif isinstance(e, Property) and isinstance(e.obj, Variable):
            if branches is not None and e.obj.name in branches.own:
                raise SparqlExportRefused(
                    f"A property of {e.obj.name}, matched in a branch per relationship type"
                )
            v = p.prop(e.obj.name, e.name)
            select.append(f"?{v}")
            keys.append(f"?{v}")
        elif isinstance(e, Variable) and e.name in p.label:
            # A whole node is its subject IRI.
            select.append(f"?{_var_name(e.name)}")
            keys.append(f"?{_var_name(e.name)}")
        elif isinstance(e, Variable) and e.name in p.rels:
            select.append(f"?{p.rels[e.name]}")
            keys.append(f"?{p.rels[e.name]}")
        elif isinstance(e, FunctionCall):
            raise SparqlExportRefused(f"The function {e.name}() has no exact SPARQL form")
        elif _holds_map(e):
            raise SparqlExportRefused("A nested object (a map) has no SPARQL form here")
        else:
            what = {
                "MapLiteral": "A nested object (a map)",
                "MapProjection": "A nested object (a map)",
                "Case": "CASE",
                "Variable": "A whole node",
            }.get(type(e).__name__, f"{type(e).__name__}")
            raise SparqlExportRefused(f"{what} has no SPARQL form here")
    if aggregated and ret.distinct:
        raise SparqlExportRefused("DISTINCT with an aggregate")

    order: list[str] = []
    for o in ast.order_by:
        e = o.expression
        if isinstance(e, Variable) and ("", e.name) in p.bound:
            v = f"?{p.bound[('', e.name)]}"
        elif isinstance(e, Property) and isinstance(e.obj, Variable):
            if branches is not None and e.obj.name in branches.own:
                raise SparqlExportRefused(
                    f"ORDER BY a property of {e.obj.name}, matched in a branch per relationship "
                    "type"
                )
            v = f"?{p.prop(e.obj.name, e.name)}"
        else:
            raise SparqlExportRefused("ORDER BY anything but a property or an aggregate")
        if v not in counts:
            order.append(f"{'ASC' if o.null_leads else 'DESC'}(BOUND({v}))")
        order.append(f"{'DESC' if o.descending else 'ASC'}({v})")

    lines = [f"PREFIX {k}: <{v}>" for k, v in p.prefixes.items()]
    lines.append(f"SELECT {'DISTINCT ' if ret.distinct else ''}{' '.join(select)}")
    lines.append("WHERE {")
    if branches is None or not branches.groups:
        lines += p.main.lines("  ")
    else:
        for n, branch in enumerate(branches.groups):
            if n:
                lines.append("  UNION")
            lines.append("  {")
            lines += p.main.lines("    ")
            lines += branch.lines("    ")
            lines.append("  }")
    lines.append("}")
    if aggregated and keys:
        lines.append(f"GROUP BY {' '.join(keys)}")
    if order:
        lines.append(f"ORDER BY {' '.join(order)}")
    if ast.limit is not None:
        lines.append(f"LIMIT {ast.limit}")
    if ast.skip is not None:
        lines.append(f"OFFSET {ast.skip}")
    return "\n".join(lines)
