# Copyright (c) 2026 Kenneth Stott
# Canary: 4c0b7a5e-92d1-4e36-8f7b-61a3d95e2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL/PGQ's ``GRAPH_TABLE`` in the semantic dialect (REQ-2515, ISO/IEC 9075-16): read into nodes,
and written back from them.

    GRAPH_TABLE (graph MATCH (a IS customer)-[e IS bought WHERE e.qty > 1]->(b IS product)
                 WHERE a.region = 'EU' COLUMNS (a.name, b.price * e.qty AS spent))

sqlglot has no reading of it, so its own parser is taught one here, as it is the standard's JSON and
XML functions (json_standard, xml_syntax): the conditions and the columns are ordinary SQL
expressions, read by the parser's own methods, in which ``a.name`` is a column of ``a``. A part of
the standard that is not served is refused by its name (:class:`GraphTableRefused`) where it is read,
never skipped. What a pattern means is provisa.gql.pgq's, which writes it out as joins; no engine is
sent one."""

# Requirements: REQ-2515

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NoReturn

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.tokens import TokenType

from provisa.compiler.definitions import NotAvailableHere
from provisa.transpiler.sqlglot_nodes import (
    GraphEdge,
    GraphLabel,
    GraphLabelAnd,
    GraphLabelNot,
    GraphLabelOr,
    GraphName,
    GraphNode,
    GraphPath,
    GraphTable,
)

RIGHT, LEFT, ANY = "RIGHT", "LEFT", "ANY"


class GraphTableRefused(NotAvailableHere):
    """A GRAPH_TABLE that is not served, or that names what its graph has not, refused by name."""

    def __init__(self, why: str) -> None:
        super().__init__(f"GRAPH_TABLE: {why}")


def not_served(part: str) -> NoReturn:
    raise GraphTableRefused(f"{part} is not served")


# ---- read ------------------------------------------------------------------------------------

#: What may stand before a path pattern and is not served, by its first word.
_PREFIXES = {
    "ANY": "a path search (ANY, ANY SHORTEST)",
    "ALL": "a path search (ALL, ALL SHORTEST)",
    "SHORTEST": "a path search (SHORTEST)",
    "TRAIL": "the path mode TRAIL",
    "ACYCLIC": "the path mode ACYCLIC",
    "SIMPLE": "the path mode SIMPLE",
}
#: The tokens a quantifier starts with.
_QUANTIFIERS = {
    TokenType.L_BRACE: "{m,n}",
    TokenType.STAR: "*",
    TokenType.PLUS: "+",
    TokenType.PLACEHOLDER: "?",
}


def _at(self: Any, token: TokenType, ahead: int = 0) -> bool:
    """Whether the token ``ahead`` of the parser's position is a ``token``."""
    index = self._index + ahead
    return index < len(self._tokens) and self._tokens[index].token_type == token


def _refuse_quantifier(self: Any) -> None:
    for token, said in _QUANTIFIERS.items():
        if _at(self, token):
            not_served(f"a quantifier ({said}), a path of no fixed length,")


def _label(self: Any) -> exp.Expr:
    """One label, ``%``, a label expression in parentheses, or the negation of one of those."""
    if self._match(TokenType.NOT):
        return self.expression(GraphLabelNot(this=_label(self)))
    if self._match(TokenType.L_PAREN):
        held = _labels(self)
        if not self._match(TokenType.R_PAREN):
            self.raise_error("GRAPH_TABLE: expected the end of a label expression in parentheses")
        return held
    if self._match(TokenType.MOD):
        return self.expression(GraphLabel(expressions=[]))
    parts = [self._parse_id_var()]
    while self._match(TokenType.DOT):
        parts.append(self._parse_id_var())
    if None in parts:
        self.raise_error("GRAPH_TABLE: expected a label")
    return self.expression(GraphLabel(expressions=parts))


def _joined(
    self: Any, kind: type[exp.Expr], token: TokenType, read: Callable[[Any], exp.Expr]
) -> exp.Expr:
    held = [read(self)]
    while self._match(token):
        held.append(read(self))
    if len(held) == 1:
        return held[0]
    flat = [e for h in held for e in (h.expressions if isinstance(h, kind) else [h])]
    return self.expression(kind(expressions=flat))


def _labels(self: Any) -> exp.Expr:
    """A label expression: ``!`` binds closest, then ``&``, then ``|``."""
    return _joined(
        self,
        GraphLabelOr,
        TokenType.PIPE,
        lambda p: _joined(p, GraphLabelAnd, TokenType.AMP, _label),
    )


def _label_expression(self: Any) -> exp.Expr | None:
    """``IS a|b`` (``:`` for IS), or None where no label is written."""
    if not (self._match(TokenType.IS) or self._match(TokenType.COLON)):
        return None
    return _labels(self)


def _element(self: Any, closing: TokenType) -> dict[str, exp.Expr | None]:
    """What stands between an element's brackets, the closing one consumed."""
    variable = None
    if not any(_at(self, t) for t in (TokenType.IS, TokenType.COLON, TokenType.WHERE, closing)):
        variable = self._parse_id_var()
        if variable is None:
            self.raise_error("GRAPH_TABLE: expected a variable, IS or WHERE")
    label = _label_expression(self)
    where = self._parse_disjunction() if self._match(TokenType.WHERE) else None
    if not self._match(closing):
        self.raise_error("GRAPH_TABLE: expected the end of a pattern's element")
    return {"this": variable, "label": label, "where": where}


def _node(self: Any) -> exp.Expr:
    if not self._match(TokenType.L_PAREN):
        self.raise_error("GRAPH_TABLE: expected a node pattern, (variable IS label)")
    if _at(self, TokenType.L_PAREN) or _at(self, TokenType.EQ, 1):
        not_served("a path pattern in parentheses")
    node = self.expression(GraphNode(**_element(self, TokenType.R_PAREN)))
    _refuse_quantifier(self)
    return node


def _edge(self: Any) -> exp.Expr | None:
    """The edge pattern at the parser's position, or None where the path ends here."""
    if _at(self, TokenType.RLIKE) or (_at(self, TokenType.LT) and _at(self, TokenType.RLIKE, 1)):
        not_served("an undirected edge (~): every edge has a source and a destination, so it")
    parts: dict[str, exp.Expr | None] = {}
    if self._match(TokenType.ARROW):
        direction = RIGHT
    elif self._match(TokenType.LR_ARROW):
        direction = ANY
    else:
        left = self._match_pair(TokenType.LT, TokenType.DASH)
        if not left and not self._match(TokenType.DASH):
            return None
        if _at(self, TokenType.SLASH):
            not_served("a simplified path pattern (-/label/->)")
        if self._match(TokenType.L_BRACKET):
            parts = _element(self, TokenType.R_BRACKET)
            right = self._match(TokenType.ARROW)
            if not right and not self._match(TokenType.DASH):
                self.raise_error("GRAPH_TABLE: expected - or -> after an edge pattern's ]")
            direction = (ANY if right else LEFT) if left else (RIGHT if right else ANY)
        else:
            direction = LEFT if left else ANY
    _refuse_quantifier(self)
    return self.expression(GraphEdge(**parts, direction=exp.var(direction)))


def _path(self: Any) -> exp.Expr:
    if _at(self, TokenType.EQ, 1):
        not_served("a path variable")
    if self._match_text_seq("WALK"):  # the path mode of a pattern that names none
        self._match_texts(("PATH", "PATHS"))
    for word, part in _PREFIXES.items():
        if self._match_text_seq(word):
            not_served(part)
    parts = [_node(self)]
    while (edge := _edge(self)) is not None:
        parts += [edge, _node(self)]
    if _at(self, TokenType.L_PAREN):
        self.raise_error("GRAPH_TABLE: expected an edge between two node patterns")
    if _at(self, TokenType.PIPE):
        not_served("a union of path patterns (|)")
    return self.expression(GraphPath(expressions=parts))


def _column(self: Any) -> exp.Expr:
    value = self._parse_disjunction()
    if value is None:
        raise GraphTableRefused("COLUMNS (...) lists at least one column, none of them empty")
    if not self._match(TokenType.ALIAS):
        return value
    return self.expression(exp.Alias(this=value, alias=self._parse_id_var(any_token=True)))


def graph_name(self: Any) -> exp.Expr:
    name = self._parse_id_var()
    db = None
    if self._match(TokenType.DOT):
        db, name = name, self._parse_id_var()
    if name is None:
        self.raise_error("expected a property graph's name")
    return self.expression(GraphName(this=name, db=db))


def _parse_graph_table(self: Any) -> exp.Expr:
    """``GRAPH_TABLE``'s arguments: the parser stands after its opening parenthesis, and matches
    the closing one itself."""
    graph = graph_name(self)
    if not self._match_text_seq("MATCH"):
        self.raise_error("GRAPH_TABLE: expected MATCH after the graph's name")
    if self._match_text_seq("DIFFERENT"):
        not_served("the match mode DIFFERENT EDGES")
    if self._match_text_seq("REPEATABLE"):  # the match mode of a statement that names none
        if not self._match_texts(("ELEMENT", "ELEMENTS")):
            self.raise_error("GRAPH_TABLE: expected REPEATABLE ELEMENTS")
    paths = self._parse_csv(lambda: _path(self))
    if self._match_text_seq("KEEP"):
        not_served("KEEP")
    where = self._parse_disjunction() if self._match(TokenType.WHERE) else None
    if self._match_text_seq("ONE", "ROW", "PER") and not self._match_text_seq("MATCH"):
        not_served("ONE ROW PER VERTEX or STEP")
    if not self._match_text_seq("COLUMNS"):
        self.raise_error("GRAPH_TABLE: expected COLUMNS (...)")
    columns = self._parse_wrapped_csv(lambda: _column(self))
    if self._match_text_seq("EXPORT"):
        not_served("EXPORT")
    return self.expression(GraphTable(this=graph, expressions=paths, where=where, columns=columns))


# ---- written, as the standard writes it --------------------------------------------------------


def _name_sql(self: Any, e: exp.Expr) -> str:
    return ".".join(self.sql(e, part) for part in ("db", "this") if e.args.get(part) is not None)


def _label_sql(self: Any, e: exp.Expr) -> str:
    return ".".join(self.sql(part) for part in e.expressions) or "%"


def _label_part_sql(self: Any, e: exp.Expr, looser: tuple[type[exp.Expr], ...]) -> str:
    """A label expression within one that binds closer than ``looser``."""
    said = self.sql(e)
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"({said})" if isinstance(e, looser) else said


def _label_not_sql(self: Any, e: exp.Expr) -> str:
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"!{_label_part_sql(self, e.this, (GraphLabelOr, GraphLabelAnd))}"


def _element_sql(self: Any, e: exp.Expr) -> str:
    parts = [self.sql(e, "this")]
    if e.args.get("label") is not None:
        # REQ-913: writer a dialect generator writes this node once at final emission
        parts.append(f"IS {self.sql(e, 'label')}")
    if e.args.get("where") is not None:
        # REQ-913: writer a dialect generator writes this node once at final emission
        parts.append(f"WHERE {self.sql(e, 'where')}")
    return " ".join(part for part in parts if part)


def _edge_sql(self: Any, e: exp.Expr) -> str:
    before, after = {RIGHT: ("-", "->"), LEFT: ("<-", "-"), ANY: ("-", "-")}[e.text("direction")]
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"{before}[{_element_sql(self, e)}]{after}"


def _graph_table_sql(self: Any, e: exp.Expr) -> str:
    patterns = ", ".join(self.sql(path) for path in e.expressions)
    # REQ-913: writer a dialect generator writes this node once at final emission
    where = f" WHERE {self.sql(e, 'where')}" if e.args.get("where") is not None else ""
    columns = ", ".join(self.sql(column) for column in e.args["columns"])
    # REQ-913: writer a dialect generator writes this node once at final emission
    return f"GRAPH_TABLE({self.sql(e, 'this')} MATCH {patterns}{where} COLUMNS ({columns}))"


def install() -> None:
    """Teach PostgreSQL's dialect, which semantic SQL is held in, to read and write it. The
    FUNCTION_PARSERS table is replaced rather than changed (``xml_syntax.install``)."""
    Postgres.Parser.FUNCTION_PARSERS = {
        **Postgres.Parser.FUNCTION_PARSERS,
        "GRAPH_TABLE": _parse_graph_table,
    }
    transforms: dict[type[exp.Expr], Any] = {
        GraphTable: _graph_table_sql,
        GraphName: _name_sql,
        # REQ-913: writer a dialect generator writes this node once at final emission
        GraphPath: lambda self, e: "".join(self.sql(part) for part in e.expressions),
        # REQ-913: writer a dialect generator writes this node once at final emission
        GraphNode: lambda self, e: f"({_element_sql(self, e)})",
        GraphEdge: _edge_sql,
        GraphLabel: _label_sql,
        GraphLabelOr: lambda self, e: "|".join(self.sql(label) for label in e.expressions),
        GraphLabelAnd: lambda self, e: "&".join(
            _label_part_sql(self, label, (GraphLabelOr,)) for label in e.expressions
        ),
        GraphLabelNot: _label_not_sql,
    }
    for node, write in transforms.items():
        Postgres.Generator.TRANSFORMS[node] = write


install()
