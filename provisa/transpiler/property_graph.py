# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0f6c1e-3b92-4a78-9c45-e81b7f2a2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL/PGQ's ``CREATE PROPERTY GRAPH`` and ``DROP PROPERTY GRAPH`` in the semantic dialect (REQ-2515,
ISO/IEC 9075-16): read into nodes, and written back from them, as ``GRAPH_TABLE`` is (graph_table).

    CREATE PROPERTY GRAPH sales.shop
      VERTEX TABLES (sales.customers KEY (id) LABEL customer PROPERTIES (id, name),
                     sales.products LABEL product)
      EDGE TABLES (sales.purchases KEY (customer_id, product_id)
                     SOURCE KEY (customer_id) REFERENCES customers (id)
                     DESTINATION KEY (product_id) REFERENCES products (id)
                     LABEL bought PROPERTIES (qty, qty * 2 AS twice))

A declaration is an object of the model (provisa.api.property_graphs), never sent to an engine. A
part that is not served is refused by its name where it is read."""

# Requirements: REQ-2515

from __future__ import annotations

from typing import Any, NoReturn

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.tokens import TokenType

from provisa.compiler.definitions import NotAvailableHere
from provisa.transpiler.graph_table import graph_name
from provisa.transpiler.sqlglot_nodes import (
    CreatePropertyGraph,
    DropPropertyGraph,
    GraphEdgeEnd,
    GraphElementTable,
    GraphLabelClause,
    GraphProperties,
)


class PropertyGraphRefused(NotAvailableHere):
    """A property graph's declaration that is not served, or that cannot be kept, refused by name."""

    def __init__(self, why: str) -> None:
        super().__init__(f"PROPERTY GRAPH: {why}")


def _not_served(part: str) -> NoReturn:
    raise PropertyGraphRefused(f"{part} is not served")


# ---- read ------------------------------------------------------------------------------------


def _names(self: Any) -> list[exp.Expr]:
    """A list of columns in parentheses, each an identifier."""
    return self._parse_wrapped_csv(lambda: self._parse_id_var())


def _table(self: Any) -> exp.Expr:
    parts = [self._parse_id_var()]
    while self._match(TokenType.DOT):
        parts.append(self._parse_id_var())
    if None in parts or len(parts) > 2:
        self.raise_error("PROPERTY GRAPH: expected a table, written table or domain.table")
    return self.expression(exp.Table(this=parts[-1], db=parts[0] if len(parts) == 2 else None))


def _end(self: Any, said: str) -> exp.Expr:
    if not self._match_text_seq(said):
        self.raise_error(f"PROPERTY GRAPH: expected {said} of an edge table")
    key = references = None
    if self._match_text_seq("KEY"):
        key = _names(self)
        if not self._match_text_seq("REFERENCES"):
            self.raise_error(f"PROPERTY GRAPH: expected REFERENCES after the key of {said}")
    vertex = self._parse_id_var()
    if vertex is None:
        self.raise_error(f"PROPERTY GRAPH: expected the vertex table {said} is at")
    if key is not None:
        references = _names(self)
        if len(references) != len(key):
            raise PropertyGraphRefused(
                f"{said} KEY names {len(key)} columns and REFERENCES {len(references)}"
            )
    return self.expression(GraphEdgeEnd(this=vertex, key=key, references=references))


def _property(self: Any) -> exp.Expr | None:
    value = self._parse_disjunction()
    if value is None:
        self.raise_error("PROPERTY GRAPH: expected a property")
        return None
    if self._match(TokenType.ALIAS):
        return self.expression(exp.Alias(this=value, alias=self._parse_id_var(any_token=True)))
    if not isinstance(value, exp.Column) or value.args.get("table") is not None:
        raise PropertyGraphRefused(
            f"the property {value.sql('postgres')} is no column written alone, so it has no name: "
            "give it one with AS"
        )
    return value


def _properties(self: Any) -> exp.Expr | None:
    if self._match_text_seq("NO", "PROPERTIES"):
        return self.expression(GraphProperties(expressions=[]))
    if not self._match_text_seq("PROPERTIES"):
        return None
    if self._match_text_seq("ARE") or _next_is(self, "ALL"):
        if not self._match_text_seq("ALL", "COLUMNS"):
            self.raise_error("PROPERTY GRAPH: expected ALL COLUMNS")
        exclude = _names(self) if self._match_text_seq("EXCEPT") else None
        return self.expression(GraphProperties(columns=True, exclude=exclude))
    return self.expression(
        GraphProperties(expressions=self._parse_wrapped_csv(lambda: _property(self)))
    )


def _next_is(self: Any, word: str) -> bool:
    return self._curr is not None and self._curr.text.upper() == word


def _label_clauses(self: Any) -> list[exp.Expr]:
    """``[LABEL name | DEFAULT LABEL] [PROPERTIES ...]`` in turn; properties written with no label
    are the default label's."""
    clauses: list[exp.Expr] = []
    while True:
        label = None
        if self._match_text_seq("DEFAULT", "LABEL"):
            pass
        elif self._match_text_seq("LABEL"):
            label = self._parse_id_var()
            if label is None:
                self.raise_error("PROPERTY GRAPH: expected a label")
        elif clauses:
            return clauses
        else:
            properties = _properties(self)
            if properties is None:
                return clauses
            clauses.append(self.expression(GraphLabelClause(properties=properties)))
            return clauses
        clauses.append(self.expression(GraphLabelClause(this=label, properties=_properties(self))))


def _element(self: Any, edge: bool) -> exp.Expr:
    table = _table(self)
    alias = self._parse_id_var() if self._match(TokenType.ALIAS) else None
    key = _names(self) if self._match_text_seq("KEY") else None
    ends = {}
    if edge:
        ends = {"source": _end(self, "SOURCE"), "destination": _end(self, "DESTINATION")}
    return self.expression(
        GraphElementTable(this=table, alias=alias, key=key, **ends, labels=_label_clauses(self))
    )


def _tables(self: Any, edge: bool) -> list[exp.Expr] | None:
    """``VERTEX TABLES (...)`` or ``EDGE TABLES (...)``, by either of the standard's two names."""
    words = ("EDGE", "RELATIONSHIP") if edge else ("VERTEX", "NODE")
    if not any(self._match_text_seq(word, "TABLES") for word in words):
        return None
    return self._parse_wrapped_csv(lambda: _element(self, edge))


def _create(self: Any) -> exp.Expr:
    if self._match_text_seq("IF", "NOT", "EXISTS"):
        _not_served("IF NOT EXISTS")
    name = graph_name(self)
    vertices = _tables(self, edge=False)
    if vertices is None:
        raise PropertyGraphRefused("a graph has at least one table in VERTEX TABLES (...)")
    edges = _tables(self, edge=True)
    return self.expression(CreatePropertyGraph(this=name, vertices=vertices, edges=edges))


def _drop(self: Any) -> exp.Expr:
    exists = self._match_text_seq("IF", "EXISTS")
    name = graph_name(self)
    # Nothing is kept that reads a graph (a view's definition holds its joins), so the two say one.
    self._match_texts(("RESTRICT", "CASCADE"))
    return self.expression(DropPropertyGraph(this=name, exists=bool(exists)))


def _or_graph(read: Any, statement: Any) -> Any:
    def parse(self: Any) -> exp.Expr:
        if self._match_text_seq("PROPERTY", "GRAPH"):
            return read(self)
        if self._match_text_seq("OR", "REPLACE", "PROPERTY", "GRAPH"):
            _not_served("OR REPLACE, which the standard does not have,")
        return statement(self)

    return parse


def columns_named(graph: CreatePropertyGraph) -> list[tuple[exp.Table, set[str]]]:
    """Each element table of a stored declaration, with the columns of it the declaration names."""
    vertices = {v.args["alias"].name: v for v in graph.args["vertices"]}
    named = []
    for element in [*vertices.values(), *(graph.args.get("edges") or ())]:
        columns = [*element.args["key"]]
        for clause in element.args["labels"]:
            columns += [c.this for c in clause.find_all(exp.Column)]
        for end in (element.args.get("source"), element.args.get("destination")):
            if end is not None:
                columns += end.args["key"]
                referred = vertices[end.this.name].this
                named.append((referred, {c.name for c in end.args["references"]}))
        named.append((element.this, {c.name for c in columns}))
    return named


# ---- written, as the standard writes it --------------------------------------------------------


def _list_sql(self: Any, said: list[exp.Expr]) -> str:
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"({', '.join(self.sql(part) for part in said)})"


def _end_sql(self: Any, e: exp.Expr) -> str:
    if e.args.get("key") is None:
        return self.sql(e, "this")
    # REQ-913: writer a dialect generator writes this node once at final emission
    return (
        f"KEY {_list_sql(self, e.args['key'])} REFERENCES {self.sql(e, 'this')} "
        f"{_list_sql(self, e.args['references'])}"
    )


def _properties_sql(self: Any, e: exp.Expr) -> str:
    if e.args.get("columns"):
        exclude = e.args.get("exclude")
        # REQ-913: writer a dialect generator writes this node once at final emission
        less = f" EXCEPT {_list_sql(self, exclude)}" if exclude else ""
        # REQ-913: writer a dialect generator writes this node once at final emission
        return f"PROPERTIES ARE ALL COLUMNS{less}"
    if not e.expressions:
        return "NO PROPERTIES"
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"PROPERTIES {_list_sql(self, e.expressions)}"


def _label_sql(self: Any, e: exp.Expr) -> str:
    # REQ-913: writer a dialect generator writes this node once at final emission
    label = "DEFAULT LABEL" if e.args.get("this") is None else f"LABEL {self.sql(e, 'this')}"
    return " ".join(part for part in (label, self.sql(e, "properties")) if part)


def _element_sql(self: Any, e: exp.Expr) -> str:
    parts = [self.sql(e, "this")]
    for before, part in (("AS", "alias"), ("SOURCE", "source"), ("DESTINATION", "destination")):
        if part == "source" and e.args.get("key"):
            # REQ-913: writer a dialect generator writes this node once at final emission
            parts.append(f"KEY {_list_sql(self, e.args['key'])}")
        if e.args.get(part) is not None:
            parts += [before, self.sql(e, part)]
    return " ".join([*parts, *(self.sql(label) for label in e.args.get("labels") or ())])


def _create_sql(self: Any, e: exp.Expr) -> str:
    # REQ-913: writer a dialect generator writes this node once at final emission
    edges = f" EDGE TABLES {_list_sql(self, e.args['edges'])}" if e.args.get("edges") else ""
    # REQ-913: writer a dialect generator writes this node once at final emission
    return (
        f"CREATE PROPERTY GRAPH {self.sql(e, 'this')} "
        f"VERTEX TABLES {_list_sql(self, e.args['vertices'])}{edges}"
    )


def _drop_sql(self: Any, e: exp.Expr) -> str:
    exists = "IF EXISTS " if e.args.get("exists") else ""
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"DROP PROPERTY GRAPH {exists}{self.sql(e, 'this')}"


def install() -> None:
    """Teach PostgreSQL's dialect to read and write them (``graph_table.install``)."""
    read = Postgres.Parser.STATEMENT_PARSERS
    Postgres.Parser.STATEMENT_PARSERS = {
        **read,
        TokenType.CREATE: _or_graph(_create, read[TokenType.CREATE]),
        TokenType.DROP: _or_graph(_drop, read[TokenType.DROP]),
    }
    transforms: dict[type[exp.Expr], Any] = {
        CreatePropertyGraph: _create_sql,
        DropPropertyGraph: _drop_sql,
        GraphElementTable: _element_sql,
        GraphEdgeEnd: _end_sql,
        GraphLabelClause: _label_sql,
        GraphProperties: _properties_sql,
    }
    for node, write in transforms.items():
        Postgres.Generator.TRANSFORMS[node] = write


install()
