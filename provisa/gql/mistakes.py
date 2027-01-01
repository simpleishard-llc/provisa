# Copyright (c) 2026 Kenneth Stott
# Canary: b66fc41f-a618-42b7-ac6a-421207995b06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A mistake in the user's statement, refused at translation in the user's own terms (REQ-778):
it names the clause or expression, what is wrong, and the fix, before any engine runs it. Each is
a stable code with params, so the UI words it in the reader's language (serverErrors catalog)."""

from __future__ import annotations

import dataclasses
import difflib
import re
from typing import TYPE_CHECKING

from provisa.compiler.sql_validator import GovernanceRefused, ValidationViolation
from provisa.gql import vectors
from provisa.gql.expr_ast import (
    Binary,
    CypherExpr,
    FunctionCall,
    LabelPredicate,
    ListComprehension,
    ListLiteral,
    Literal,
    MapLiteral,
    Parameter,
    Property,
    Unary,
    Variable,
    walk,
)
from provisa.gql.group_by import AGGREGATES
from provisa.gql.translator_types import CypherMistake

from provisa.gql.ir import (
    CypherAST,
    MatchStep,
    NodePattern,
    PathFunction,
    PathPattern,
    ProcedureCall,
    RelPattern,
    UnwindClause,
    WithClause,
)
from provisa.security.rights import served_no_column_message

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.gql.label_map import CypherLabelMap, UnservedNode


def closest_names(name: str, known: set[str]) -> list[str]:
    """The registered names nearest ``name``: up to three, nearest first."""
    return difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.0)


def cypher_text(expr: CypherExpr) -> str | None:
    """expr as the user wrote it, for the simple expressions a message names (a variable, a
    property, a parameter, a literal); None for any other, which a message then leaves out."""
    if isinstance(expr, Variable):
        return expr.name
    if isinstance(expr, Parameter):
        return f"${expr.name}"
    if isinstance(expr, Property):
        owner = cypher_text(expr.obj)
        return None if owner is None else f"{owner}.{expr.name}"
    if isinstance(expr, Literal):
        if expr.kind == "string":
            return f'"{expr.value}"'
        if expr.kind == "null":
            return "null"
        if expr.kind == "boolean":
            return "true" if expr.value else "false"
        return str(expr.value)
    if isinstance(expr, FunctionCall):
        if expr.star:
            return f"{expr.name}(*)"
        args = [cypher_text(a) for a in expr.args]
        if any(a is None for a in args):
            return None
        return f"{expr.name}({'DISTINCT ' if expr.distinct else ''}{', '.join(args)})"  # type: ignore[arg-type]
    if isinstance(expr, Binary):
        left, right = cypher_text(expr.left), cypher_text(expr.right)
        return None if left is None or right is None else f"{left} {expr.op} {right}"
    return None


#: Python's wording of a regex error, as the reader is told it (the character at the error's
#: position fills {ch}).
_REGEX_REASONS = {
    "nothing to repeat": '"{ch}" must follow something to repeat',
    "multiple repeat": '"{ch}" repeats something that already repeats',
    "missing ), unterminated subpattern": 'a "(" is never closed',
    "unbalanced parenthesis": 'a ")" has no "(" to close',
    "unterminated character set": 'a "[" is never closed',
    "min repeat greater than max repeat": "a {{m,n}} repeat has its minimum above its maximum",
}

#: What one of the engines does not take, though Python's re does: RE2 (DuckDB) has no
#: lookaround, backreference, atomic group or possessive repeat; Java (Trino) no (?P<name>).
_ENGINE_UNSUPPORTED = (
    (re.compile(r"\(\?<?[=!]"), "a lookahead or lookbehind is not supported"),
    (re.compile(r"\\[1-9]"), "a backreference is not supported"),
    (re.compile(r"\(\?>"), "an atomic group is not supported"),
    (re.compile(r"(?<!\\)[*+?}]\+"), "a possessive repeat is not supported"),
    (
        re.compile(r"\(\?P[<=>]"),
        'a Python-style "(?P...)" group is not supported; name a group (?<name>...)',
    ),
)


def regex_problem(pattern: str) -> str | None:
    """Why pattern is no regular expression every engine takes, or None when it is one."""
    try:
        re.compile(pattern)
    except re.error as exc:
        pos = exc.pos if exc.pos is not None else 0
        ch = pattern[pos] if pos < len(pattern) else ""
        reason = _REGEX_REASONS.get(exc.msg)
        return reason.format(ch=ch) if reason is not None else exc.msg
    for construct, reason in _ENGINE_UNSUPPORTED:
        if construct.search(pattern):
            return reason
    return None


def invalid_regex(left: CypherExpr, pattern: str, why: str) -> CypherMistake:
    """The refusal of left =~ pattern whose literal pattern is no regular expression."""
    word = "".join(re.findall(r"\w+", pattern)) or "text"
    owner = cypher_text(left)
    expression = f'{owner} =~ "{pattern}"' if owner is not None else f'=~ "{pattern}"'
    return CypherMistake(
        "cypher.invalid_regex",
        f'The pattern "{pattern}" in {expression} is not a valid regular expression: {why}. '
        f'=~ takes a regular expression, e.g. ".*{word}.*", or use CONTAINS "{word}".',
        pattern=pattern,
        expression=expression,
        reason=why,
        word=word,
    )


def unknown_label(label: str, label_map: CypherLabelMap, meant: str | None = None) -> CypherMistake:
    """The refusal of a label no table this role reads has, offering three registered labels,
    the nearest to it first: ``meant`` first of all, the served label a table's internal type
    name stands for (CypherLabelMap.type_name_label)."""
    registered = (
        {nm.label for nm in label_map.nodes.values()}
        | set(label_map.nodes_by_table)
        | set(label_map.domains)
    )
    registered = {name for name in registered if not name.startswith("__")}
    if not registered:
        return CypherMistake(
            "cypher.no_labels",
            f"There is no label :{label}: this role can read no table.",
            label=label,
        )
    nearest = closest_names(label, registered)
    if meant is not None:
        nearest = [meant, *(n for n in nearest if n != meant)][:3]
    near = ", ".join(f":{n}" for n in nearest)
    return CypherMistake(
        "cypher.unknown_label",
        f"There is no label :{label}. Registered labels: {near}.",
        label=label,
        suggestions=near,
    )


def _written_labels(node: object, out: list[str]) -> None:
    """Every node label the statement writes, in its order: its patterns' and its label
    predicates' (``n:Label``), through every clause and expression."""
    if isinstance(node, (list, tuple)):
        for item in node:
            _written_labels(item, out)
        return
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, (NodePattern, LabelPredicate)):
        out.extend(node.labels)
    for f in dataclasses.fields(node):
        _written_labels(getattr(node, f.name), out)


class UnservedHopRefused(GovernanceRefused):  # REQ-442, REQ-444
    """A hop to a table the role is served no column of: an access denial (V002), as a join to it
    is in SQL, and not a mistake in the statement. It is refused at translation, ahead of the
    pipeline that records a denial, so the surface that raised it records it
    (``cypher_plan.record_unserved_hop``). ``table_ids``: the tables the statement names."""

    def __init__(self, role_id: str, labels: Iterable[str], table_ids: list[int]) -> None:
        super().__init__(
            [
                ValidationViolation("V002", served_no_column_message(role_id, label))
                for label in labels
            ]
        )
        self.table_ids = table_ids


def refuse_unserved_ends(ast: CypherAST, label_map: CypherLabelMap) -> None:  # REQ-442, REQ-444
    """Refuse a statement naming, by a node's labels or a relationship's type, a table one
    registered relationship away of which the role is served no column, saying that: it is no
    node of the role's graph (``CypherLabelMap.unserved``), yet its relationship exists."""
    if not label_map.unserved:
        return
    unserved: list[UnservedNode] = []
    patterns: list[list[str]] = []
    _unserved_ends(ast, label_map, unserved, patterns)
    if not unserved:
        return
    named = [table_id for labels in patterns for table_id in label_map.labelled_tables(labels)]
    served = {end.served_id for end in unserved}
    if not served & set(named):
        # The near end is written with no label: the relationship alone says what it is.
        named = [*sorted(served), *named]
    raise UnservedHopRefused(
        label_map.role_id or "",
        dict.fromkeys(end.label for end in unserved),
        list(dict.fromkeys([*named, *(end.table_id for end in unserved)])),
    )


def _unserved_ends(
    node: object,
    label_map: CypherLabelMap,
    unserved: list[UnservedNode],
    patterns: list[list[str]],
) -> None:
    """Add the unserved tables ``node`` names to ``unserved`` and the labels of each of its
    patterns to ``patterns``, through every clause and expression under it."""
    if isinstance(node, (list, tuple)):
        for item in node:
            _unserved_ends(item, label_map, unserved, patterns)
        return
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, (NodePattern, LabelPredicate)):
        patterns.append(list(node.labels))
        unserved += label_map.unserved_labels(list(node.labels))
    if isinstance(node, RelPattern):
        for rel_type in node.types:
            unserved += label_map.unserved_type(rel_type)
    for f in dataclasses.fields(node):
        _unserved_ends(getattr(node, f.name), label_map, unserved, patterns)


def type_name_label(ast: CypherAST, label_map: CypherLabelMap) -> CypherMistake | None:
    """The refusal of a node label that is a table's internal type name, not a served label
    (Domain:Table): naming the served label it stands for (REQ-572)."""
    labels: list[str] = []
    _written_labels(ast, labels)
    for label in labels:
        nm = label_map.type_name_label(label_map.canonical_label(label))
        if nm is not None:
            return unknown_label(label, label_map, meant=nm.label)
    return None


_NUMBER_TYPES = re.compile(
    r"^(tinyint|smallint|int|integer|bigint|hugeint|decimal|numeric|real|float|double)", re.I
)
_TEXT_TYPES = re.compile(r"^(varchar|text|char|character|string|nvarchar)", re.I)
_BOOLEAN_TYPES = re.compile(r"^(bool|boolean)$", re.I)


def kind_of_type(data_type: str) -> str | None:
    """number / text / boolean for a registered type a literal can be told apart from, or None
    for one an engine compares a literal's text to by its own rules (a date, a timestamp)."""
    if _NUMBER_TYPES.match(data_type):
        return "number"
    if _TEXT_TYPES.match(data_type):
        return "text"
    if _BOOLEAN_TYPES.match(data_type):
        return "boolean"
    return None


def _kind_of_literal(lit: Literal) -> str | None:
    """number / text / boolean for a literal; a string that reads as a number is either."""
    if lit.kind == "number":
        return "number"
    if lit.kind == "boolean":
        return "boolean"
    if lit.kind == "string":
        return "text"
    return None


def _reads_as_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def type_mismatch(
    op: str, prop: Property, data_type: str, lit: Literal, prop_first: bool
) -> CypherMistake | None:
    """The refusal of ``prop op lit`` (or ``lit op prop``) whose literal is of a kind the
    property's registered type is never equal or ordered to; None when they compare."""
    column = kind_of_type(data_type)
    value = _kind_of_literal(lit)
    if column is None or value is None or column == value:
        return None
    if column == "number" and value == "text" and _reads_as_number(str(lit.value)):
        return None
    name = cypher_text(prop)
    shown = cypher_text(lit)
    if name is None or shown is None:
        return None
    expression = f"{name} {op} {shown}" if prop_first else f"{shown} {op} {name}"
    if column == "number":
        fix = f"Compare {name} to a number, e.g. {name} {op} 10."
    elif column == "text":
        fix = f'Quote the value: {name} {op} "{lit.value}".'
    else:
        fix = f"Compare {name} to true or false."
    return CypherMistake(
        "cypher.type_mismatch",
        f"In {expression}, {shown} cannot be compared with {name}, which is of type "
        f"{data_type}. {fix}",
        expression=expression,
        property=name,
        property_type=data_type,
        value=shown,
        fix=fix,
    )


#: The fields a statement binds a name with: a pattern's node, relationship and path variables,
#: an UNWIND's, a projection's alias, a CALL's imported variables, and an expression's own
#: (a list comprehension's, a quantifier's, a reduce's).
_BINDERS = {
    ("NodePattern", "variable"),
    ("RelPattern", "variable"),
    ("MatchClause", "variable"),
    ("UnwindClause", "variable"),
    ("ReturnItem", "alias"),
    ("ListComprehension", "var"),
    ("Quantifier", "var"),
    ("Reduce", "accumulator"),
    ("Reduce", "var"),
    ("PatternComprehension", "path_var"),
}


def _names(node: object, bound: set[str], used: list[str]) -> None:
    """Every name ``node`` binds (into ``bound``) and every variable it reads (into ``used``, in
    the order the statement writes them), through every clause and expression under it."""
    if isinstance(node, (list, tuple)):
        for item in node:
            _names(item, bound, used)
        return
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return
    kind = type(node).__name__
    if isinstance(node, Variable):
        used.append(node.name)
    if kind == "MapProjection":
        used.append(node.var)  # type: ignore[attr-defined]
    if kind == "CallSubquery":
        bound.update(node.imported_vars)  # type: ignore[attr-defined]
    if kind == "ProcedureCall":  # REQ-2168: YIELD binds each variable it names
        bound.update(var for _, var in node.yields)  # type: ignore[attr-defined]
    for f in dataclasses.fields(node):
        value = getattr(node, f.name)
        if (kind, f.name) in _BINDERS and isinstance(value, str):
            bound.add(value)
        else:
            _names(value, bound, used)


def _carried(item: object) -> str | None:
    """The variable a WITH item carries on: its alias, or the variable it names unaliased."""
    alias = getattr(item, "alias", None)
    expression = getattr(item, "expression", None)
    return alias or (expression.name if isinstance(expression, Variable) else None)


def yield_rebinding(ast: CypherAST) -> CypherMistake | None:  # REQ-2168
    """The refusal of a CALL whose YIELD binds a variable already in scope (openCypher
    VariableAlreadyBound): ``WITH 'Hi' AS label CALL test.labels() YIELD label``. A WITH carries
    on only what it projects, so a variable it drops may be yielded again."""
    scope: set[str] = set()
    for step in ast.pipeline:
        if isinstance(step, WithClause):
            scope = {carried for item in step.items if (carried := _carried(item))}
            continue
        if isinstance(step, ProcedureCall):
            for _, variable in step.yields:
                if variable in scope:
                    return CypherMistake(
                        "cypher.variable_already_bound",
                        f"YIELD after CALL {step.name} binds {variable}, which the statement "
                        f"already binds: yield it under another name (YIELD column AS other).",
                        variable=variable,
                        procedure=step.name,
                    )
                scope.add(variable)
            continue
        _names(step, scope, [])
    return None


def _clause_of(name: str, ast: CypherAST) -> str:
    """The clause of ``ast`` that first reads ``name``: WITH, WHERE, UNWIND, RETURN or ORDER BY."""
    parts: list[tuple[str, object]] = []
    for step in ast.pipeline:
        if isinstance(step, WithClause):
            parts.append(("WITH", step.items))
            parts.append(("WHERE", step.where))
        elif isinstance(step, MatchStep):
            parts.append(("WHERE", step.where))
        elif isinstance(step, UnwindClause):
            parts.append(("UNWIND", step.expression))
        elif type(step).__name__ == "ProcedureCall":
            parts.append(("CALL", step.args))  # type: ignore[attr-defined]
            parts.append(("WHERE", step.where))  # type: ignore[attr-defined]
    parts.append(("RETURN", ast.return_clause))
    parts.append(("ORDER BY", ast.order_by))
    for clause, part in parts:
        used: list[str] = []
        _names(part, set(), used)
        if name in used:
            return clause
    return "MATCH"


def _property_owners(ast: CypherAST, name: str, label_map: CypherLabelMap) -> list[tuple[str, str]]:
    """Each (variable, label) the statement binds whose label's table has a property ``name``,
    in the order the statement binds them."""
    owners: list[tuple[str, str]] = []

    def visit(node: object) -> None:
        if isinstance(node, (list, tuple)):
            for item in node:
                visit(item)
            return
        if not dataclasses.is_dataclass(node) or isinstance(node, type):
            return
        if isinstance(node, NodePattern) and node.variable and node.labels:
            labels = [label_map.canonical_label(lbl) for lbl in node.labels]
            label = ":".join(labels)
            for nm in label_map.nodes.values():
                named = nm.label == label or (len(labels) == 1 and nm.table_label == labels[0])
                if named and name in nm.properties and (node.variable, label) not in owners:
                    owners.append((node.variable, label))
        for f in dataclasses.fields(node):
            visit(getattr(node, f.name))

    visit(ast)
    return owners


def undefined_variable(
    ast: CypherAST, label_map: CypherLabelMap | None = None
) -> CypherMistake | None:
    """The refusal of a statement that reads a variable nothing in it binds -- no MATCH pattern,
    WITH, UNWIND, CALL or comprehension -- naming it, its clause, and the variables it binds. With
    the role's ``label_map``, a name that is a property of a bound variable's label is offered as
    that variable's property (``COUNT(id)`` meant ``a.id``)."""
    bound: set[str] = set()
    used: list[str] = []
    _names(ast, bound, used)
    for name in used:
        if name in bound:
            continue
        clause = _clause_of(name, ast)
        # The RETURN's own aliases bind only for its ORDER BY: they are no variables to offer.
        returned = {i.alias for i in ast.return_clause.items} if ast.return_clause else set()
        named = ", ".join(sorted(bound - returned))
        if not named:
            return CypherMistake(
                "cypher.no_variables",
                f"{clause} reads {name}, but the statement binds no variable: a variable is bound "
                "by a MATCH pattern, WITH, UNWIND or CALL.",
                variable=name,
                clause=clause,
            )
        base = (
            f"{clause} reads {name}, which nothing in the statement binds: a variable is bound by "
            f"a MATCH pattern, WITH, UNWIND or CALL. Bound here: {named}."
        )
        owners = _property_owners(ast, name, label_map) if label_map is not None else []
        if len(owners) == 1:
            var, label = owners[0]
            return CypherMistake(
                "cypher.undefined_variable_property",
                f"{base} Did you mean {var}.{name}? {var} is bound to :{label}, which has a "
                f"property {name}.",
                variable=name,
                clause=clause,
                bound=named,
                suggestion=f"{var}.{name}",
                owner=var,
                label=label,
            )
        if owners:
            suggestions = " or ".join(f"{var}.{name}" for var, _ in owners)
            return CypherMistake(
                "cypher.undefined_variable_properties",
                f"{base} Did you mean {suggestions}? Each is bound to a label with a property "
                f"{name}.",
                variable=name,
                clause=clause,
                bound=named,
                suggestions=suggestions,
            )
        return CypherMistake(
            "cypher.undefined_variable", base, variable=name, clause=clause, bound=named
        )
    return None


def _aggregates(expr: object) -> list[FunctionCall]:
    """The aggregate calls in ``expr`` (not inside a statement of its own, EXISTS { } and the like)."""
    if not isinstance(expr, CypherExpr):
        return []
    return [n for n in walk(expr) if isinstance(n, FunctionCall) and n.name.lower() in AGGREGATES]


def _call_text(call: FunctionCall) -> str:
    """The aggregate as written, or its name with its arguments elided where one is no simple
    expression (a message names the call either way)."""
    written = cypher_text(call)
    return written if written is not None else f"{call.name}(...)"


def aggregate_misuse(ast: CypherAST) -> CypherMistake | None:
    """The refusal of an aggregate where Cypher takes none: in a WHERE (a row filter, before any
    grouping) or inside another aggregate."""
    for step in ast.pipeline:
        where = step.where if isinstance(step, (MatchStep, WithClause)) else None
        if where is None:
            continue
        found = _aggregates(where.expression)
        if found:
            call = _call_text(found[0])
            return CypherMistake(
                "cypher.aggregate_in_where",
                f"WHERE cannot use the aggregate {call}: WHERE filters rows before they are "
                "grouped. Aggregate in a WITH and filter after it.",
                aggregate=call,
            )
    items = [i for w in ast.with_clauses for i in w.items]
    items += ast.return_clause.items if ast.return_clause is not None else []
    for item in items:
        for comprehension in walk(item.expression):
            if not isinstance(comprehension, ListComprehension):
                continue
            inside = [comprehension.predicate, comprehension.projection]
            found = [c for part in inside for c in _aggregates(part)]
            if found:
                call = _call_text(found[0])
                return CypherMistake(
                    "cypher.aggregate_in_list",
                    f"[{comprehension.var} IN ... | {call}] aggregates inside a list comprehension, "
                    "which reads one list at a time. Aggregate in a WITH first and use its result "
                    "in the list.",
                    variable=comprehension.var,
                    aggregate=call,
                )
    for item in items:
        for call in _aggregates(item.expression):
            for arg in call.args:
                nested = _aggregates(arg)
                if nested:
                    outer = _call_text(call)
                    inner = _call_text(nested[0])
                    return CypherMistake(
                        "cypher.nested_aggregate",
                        f"{outer} aggregates the aggregate {inner}: an aggregate cannot be taken "
                        "of another. Aggregate in a WITH first.",
                        outer=outer,
                        inner=inner,
                    )
    return None


def _kind_conflict(variable: str, kinds: tuple[str, str]) -> CypherMistake:
    if "value" in kinds or "list" in kinds:
        return CypherMistake(
            "cypher.value_as_node",
            f"MATCH reads {variable} as a node or relationship, and the statement binds it to a "
            "value that is neither. Give the node its own variable.",
            variable=variable,
        )
    if "path" in kinds:
        return CypherMistake(
            "cypher.path_variable_reused",
            f"{variable} names the path and a node or relationship in it: a variable names one "
            "thing. Give each its own variable.",
            variable=variable,
        )
    return CypherMistake(
        "cypher.node_and_relationship",
        f"{variable} names both a node and a relationship: a variable names one thing. Give each "
        "its own variable.",
        variable=variable,
    )


def _length_of_entity(expressions: list[CypherExpr], kinds: dict[str, str]) -> CypherMistake | None:
    for expr in expressions:
        for call in walk(expr):
            if not (isinstance(call, FunctionCall) and call.name.lower() == "length"):
                continue
            arg = call.args[0] if len(call.args) == 1 else None
            if isinstance(arg, Variable) and kinds.get(arg.name) in ("node", "relationship"):
                return CypherMistake(
                    "cypher.length_of_entity",
                    f"length({arg.name}) takes a path, and {arg.name} is a node or relationship. "
                    "Bind a path, MATCH p = ..., and take length(p).",
                    variable=arg.name,
                )
    return None


def variable_misuse(ast: CypherAST) -> CypherMistake | None:
    """The refusal of a variable used as two things -- a node and a relationship, or a path and a
    part of it -- or of length() taken of a node or relationship. What a variable names is read from
    the MATCH patterns since the last WITH, which projects a fresh set."""
    kinds: dict[str, str] = {}
    for step in ast.pipeline:
        if isinstance(step, WithClause):
            found = _length_of_entity([i.expression for i in step.items], kinds)
            if found is not None:
                return found
            # A variable bound to null is no value a pattern refuses: an OPTIONAL MATCH from it
            # matches nothing (REQ-778, amended 2026-10-27; translator._null_bound_matches).
            # A list a WITH binds is no node or relationship, and is the relationships a
            # variable-length relationship takes (MATCH (a)-[rs*]->(b), REQ-348).
            kinds = {
                item.alias: "list" if isinstance(item.expression, ListLiteral) else "value"
                for item in step.items
                if item.alias
                and isinstance(item.expression, (Literal, ListLiteral, MapLiteral))
                and not (isinstance(item.expression, Literal) and item.expression.kind == "null")
            }
            continue
        if not isinstance(step, MatchStep):
            continue
        for clause in step.matches:
            pattern = clause.pattern
            if isinstance(pattern, PathFunction):
                pattern = pattern.pattern
            if not isinstance(pattern, PathPattern):
                continue
            named = [(n.variable, "node") for n in pattern.nodes]
            named += [
                (r.variable, "relationship")
                for r in pattern.rels
                if not (r.variable_length and kinds.get(r.variable or "") == "list")
            ]
            if clause.variable is not None:
                named.append((clause.variable, "path"))
            for variable, kind in named:
                if variable is None:
                    continue
                bound = kinds.setdefault(variable, kind)
                if bound != kind:
                    return _kind_conflict(variable, (bound, kind))
                if kind == "path":
                    continue
                if variable == clause.variable:
                    return _kind_conflict(variable, (kind, "path"))
    if ast.return_clause is None:
        return None
    return _length_of_entity([i.expression for i in ast.return_clause.items], kinds)


def _columns(ast: CypherAST) -> list[str]:
    items = ast.return_clause.items if ast.return_clause is not None else []
    return [item.alias or item.name for item in items]


def _unions(ast: CypherAST) -> tuple[list[CypherAST], list[bool]]:
    """The statements a UNION chain joins, in order, and whether each join is UNION ALL."""
    parts, alls = [ast], []
    while parts[-1].union_parts:
        following, is_all = parts[-1].union_parts[0]
        parts.append(following)
        alls.append(is_all)
    return parts, alls


def projection_misuse(ast: CypherAST) -> CypherMistake | None:
    """The refusal of two columns of one name in a RETURN or WITH, of UNION joining statements
    whose columns differ, or of UNION and UNION ALL mixed in one statement."""
    parts, alls = _unions(ast)
    for part in parts:
        clauses = [("WITH", [i.alias or i.name for i in w.items]) for w in part.with_clauses]
        clauses.append(("RETURN", _columns(part)))
        for clause, columns in clauses:
            repeated = next((c for n, c in enumerate(columns) if c in columns[:n]), None)
            if repeated is not None:
                return CypherMistake(
                    "cypher.column_name_conflict",
                    f"{clause} names two columns {repeated}: each column has its own name. Rename "
                    "one with AS.",
                    clause=clause,
                    column=repeated,
                )
    if len(set(alls)) > 1:
        return CypherMistake(
            "cypher.union_mixed",
            "UNION and UNION ALL are mixed in one statement: use one of them throughout.",
        )
    first = _columns(parts[0])
    for part in parts[1:]:
        other = _columns(part)
        if other != first:
            return CypherMistake(
                "cypher.union_columns_differ",
                f"The statements UNION joins return different columns, {', '.join(first)} and "
                f"{', '.join(other)}: each returns the same column names.",
                first=", ".join(first),
                second=", ".join(other),
            )
    return None


def _uncovered(node: object, covered: set[str], out: list[str]) -> None:
    """Each variable ``node`` reads outside every part of it a projection keeps (``covered``,
    as cypher_text writes them), into ``out``; one a comprehension binds is its own."""
    if isinstance(node, (list, tuple)):
        for item in node:
            _uncovered(item, covered, out)
        return
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, CypherExpr) and cypher_text(node) in covered:
        return
    if isinstance(node, Variable):
        out.append(node.name)
        return
    inner: list[str] = []
    for f in dataclasses.fields(node):
        _uncovered(getattr(node, f.name), covered, inner)
    own = getattr(node, "var", None)
    out.extend(n for n in inner if not (isinstance(own, str) and n == own))


def projection_scope_misuse(ast: CypherAST) -> CypherMistake | None:
    """The refusal of a WITH expression with no name (WITH a, count(*)), and of an ORDER BY after
    DISTINCT or an aggregation reading what that projection does not keep: its rows are the
    projection's, so only its columns, or an expression it projects, can order them."""
    parts, _ = _unions(ast)
    for part in parts:
        for w in part.with_clauses:
            for item in w.items:
                if item.alias is None and not isinstance(item.expression, Variable):
                    written = item.name or cypher_text(item.expression) or "an expression"
                    return CypherMistake(
                        "cypher.with_needs_alias",
                        f"WITH carries {written} with no name: a WITH names each expression it "
                        f"carries on. Name it with AS, e.g. {written} AS value.",
                        expression=written,
                    )
        clauses: list[tuple[str, list, bool, list]] = [
            ("WITH", w.items, w.distinct, w.order_by) for w in part.with_clauses
        ]
        if part.return_clause is not None:
            ret = part.return_clause
            clauses.append(("RETURN", ret.items, ret.distinct, part.order_by))
        for clause, items, distinct, order_by in clauses:
            if not order_by or not (distinct or any(_aggregates(i.expression) for i in items)):
                continue
            kept = {i.alias for i in items if i.alias} | {
                i.expression.name for i in items if isinstance(i.expression, Variable)
            }
            # Each item, and each aggregate an item takes anywhere in it ({count: count(*)}).
            covered = {
                t
                for i in items
                for e in [i.expression, *(c for c in _aggregates(i.expression))]
                if (t := cypher_text(e)) is not None
            }
            for order in order_by:
                read: list[str] = []
                _uncovered(order.expression, covered, read)
                gone = next((n for n in read if n not in kept), None)
                if gone is not None:
                    why = "DISTINCT" if distinct else "aggregation"
                    return CypherMistake(
                        "cypher.order_by_not_projected",
                        f"ORDER BY reads {gone}, which the {clause} with {why} does not keep: its "
                        f"rows are the {clause}'s, so ORDER BY reads what it projects. Project "
                        f"{gone} in the {clause}, or order by a column it returns.",
                        variable=gone,
                        clause=clause,
                    )
    return None


def _statement_expressions(ast: CypherAST) -> list[CypherExpr]:
    found: list[CypherExpr] = []
    for step in ast.pipeline:
        if isinstance(step, WithClause):
            found += [i.expression for i in step.items]
        where = step.where if isinstance(step, (MatchStep, WithClause)) else None
        if where is not None:
            found.append(where.expression)
    if ast.return_clause is not None:
        found += [i.expression for i in ast.return_clause.items]
    return found


def _not_boolean(expr: CypherExpr) -> bool:
    """A value written in the statement that is no boolean and no null."""
    if isinstance(expr, Literal):
        return expr.kind not in ("boolean", "null")
    return isinstance(expr, (ListLiteral, MapLiteral))


def expression_misuse(ast: CypherAST) -> CypherMistake | None:
    """The refusal of AND, OR, XOR or NOT given a value written in the statement that is no
    boolean, or of an aggregate of rand(), whose value changes on every call."""
    for expr in _statement_expressions(ast):
        for node in walk(expr):
            if isinstance(node, Binary) and node.op in ("AND", "OR", "XOR"):
                operands = [node.left, node.right]
                operator = node.op
            elif isinstance(node, Unary) and node.op.upper() == "NOT":
                operands = [node.operand]
                operator = "NOT"
            else:
                operands = []
                operator = ""
            if any(_not_boolean(o) for o in operands):
                return CypherMistake(
                    "cypher.boolean_operand",
                    f"{operator} takes true, false or null, and is given a value of another type "
                    "written in the statement.",
                    operator=operator,
                )
            if isinstance(node, FunctionCall) and node.name.lower() in AGGREGATES:
                random = [
                    n
                    for a in node.args
                    for n in walk(a)
                    if isinstance(n, FunctionCall) and n.name.lower() == "rand"
                ]
                if random:
                    call = _call_text(node)
                    return CypherMistake(
                        "cypher.nondeterministic_aggregate",
                        f"{call} aggregates rand(), which changes on every call. Compute it in a "
                        "WITH first and aggregate the result.",
                        aggregate=call,
                    )
    return None


#: The functions a Cypher statement may call by a bare name: Neo4j's built-in functions (its
#: Cypher manual's function list), and log2() and relationship(), which Provisa adds. A namespaced name
#: (apoc.text.join, date.truncate) is no bare name: the translator lowers Cypher's own, and the
#: role's Cypher command bindings resolve the rest, refusing one they do not hold by name.
CYPHER_FUNCTIONS = frozenset(
    {
        # aggregating
        "avg", "collect", "count", "max", "min", "percentilecont", "percentiledisc", "stdev",
        "stdevp", "sum",
        # predicate
        "exists", "isempty",
        # scalar
        "char_length", "character_length", "coalesce", "elementid", "endnode", "head", "id",
        "last", "length", "nullif", "properties", "randomuuid", "size", "startnode", "timestamp",
        "toboolean", "tobooleanornull", "tofloat", "tofloatornull", "tointeger",
        "tointegerornull", "type", "valuetype",
        # list
        "keys", "labels", "nodes", "range", "relationship", "relationships", "reverse", "tail",
        "tobooleanlist", "tofloatlist", "tointegerlist", "tostringlist",
        # mathematical
        "abs", "ceil", "floor", "isnan", "rand", "round", "sign", "e", "exp", "log", "log10",
        "log2", "sqrt", "acos", "asin", "atan", "atan2", "cos", "cot", "degrees", "haversin",
        "pi", "radians", "sin", "tan",
        # string
        "btrim", "left", "lower", "ltrim", "normalize", "replace", "right", "rtrim", "split",
        "substring", "tolower", "tostring", "tostringornull", "toupper", "trim", "upper",
        # spatial and temporal
        "point", "date", "datetime", "localdatetime", "localtime", "time", "duration",
    }
)  # fmt: skip

#: Cypher's own namespaces: a call in one of them is one of the functions the translator lowers
#: (temporal's clocks, truncate and epoch readings, duration's, a point's, a vector's), never a
#: command binding.
CYPHER_NAMESPACED_FUNCTIONS = frozenset(
    {
        *(
            f"{kind}.{member}"
            for kind in ("date", "datetime", "localdatetime", "localtime", "time")
            for member in ("transaction", "statement", "realtime", "truncate")
        ),
        "datetime.fromepoch",
        "datetime.fromepochmillis",
        "duration.between",
        "duration.inmonths",
        "duration.indays",
        "duration.inseconds",
        "point.distance",
        "point.withinbbox",
        *vectors.FUNCTIONS,
    }
)
_CYPHER_NAMESPACES = frozenset(n.rpartition(".")[0] for n in CYPHER_NAMESPACED_FUNCTIONS)


def _known(name: str) -> bool:
    """Whether Cypher has the function ``name``, or it is left to the role's Cypher command
    bindings (a namespaced name outside Cypher's own namespaces)."""
    lowered = name.lower()
    namespace, dot, _ = lowered.rpartition(".")
    if not dot:
        return lowered in CYPHER_FUNCTIONS
    return namespace not in _CYPHER_NAMESPACES or lowered in CYPHER_NAMESPACED_FUNCTIONS


def _calls(node: object, out: list[FunctionCall]) -> None:
    """Every function call ``node`` holds, in the order the statement writes them, through every
    clause and expression under it."""
    if isinstance(node, (list, tuple)):
        for item in node:
            _calls(item, out)
        return
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return
    if isinstance(node, FunctionCall):
        out.append(node)
    for f in dataclasses.fields(node):
        _calls(getattr(node, f.name), out)


def unknown_function(ast: CypherAST) -> CypherMistake | None:
    """The refusal of a call to a function Cypher does not have, in Neo4j's words ("Unknown
    function 'stats'"): never handed to the engine, whose own function of that name (DuckDB's
    stats()) would answer it with a value Cypher never gives."""
    found: list[FunctionCall] = []
    _calls(ast, found)
    for call in found:
        if not _known(call.name):
            return CypherMistake(
                "cypher.unknown_function", f"Unknown function '{call.name}'", name=call.name
            )
    return None
